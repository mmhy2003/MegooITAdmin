/**
 * Plays a recording into a read-only terminal: the output and the sizes at their times, never what was typed.
 * Times are on the playback clock, which is the recording's own unless idle time is skipped, when a gap over
 * `IDLE_CAP_MS` plays as `IDLE_CAP_MS`.
 */
import type { Recording } from "@/lib/recording/format";

export interface ViewTerminal {
  write(data: Uint8Array | string): void;
  reset(): void;
  resize(cols: number, rows: number): void;
}

export const IDLE_CAP_MS = 2000;
export type Speed = 1 | 2 | 4;
export type PlayerState = {
  playing: boolean;
  positionMs: number;
  durationMs: number;
  speed: Speed;
  skipIdle: boolean;
  finished: boolean;
};

export class RecordingPlayer {
  readonly #terminal: ViewTerminal;
  readonly #recording: Recording;
  readonly #onChange: (state: PlayerState) => void;
  /** The playback time of each event, then of the recording's end. */
  #times: number[] = [];
  /** The next event to apply. */
  #next = 0;
  /** The position when the clock last started or stopped, and the wall time it did. */
  #base = 0;
  #since = 0;
  #playing = false;
  #finished = false;
  #speed: Speed = 1;
  #skipIdle = false;
  #timer: ReturnType<typeof setTimeout> | null = null;

  constructor(terminal: ViewTerminal, recording: Recording, onChange: (state: PlayerState) => void) {
    this.#terminal = terminal;
    this.#recording = recording;
    this.#onChange = onChange;
    this.#times = this.#playbackTimes();
    const first = recording.events.find((event) => event.kind === "resize");
    if (first) terminal.resize(first.cols!, first.rows!);
  }

  play(): void {
    if (this.#playing) return;
    if (this.#finished) this.#seekTo(0);
    this.#playing = true;
    this.#since = Date.now();
    this.#schedule();
    this.#changed();
  }

  pause(): void {
    if (!this.#playing) return;
    this.#base = this.#position();
    this.#playing = false;
    this.#clear();
    this.#changed();
  }

  setSpeed(speed: Speed): void {
    this.#rebase();
    this.#speed = speed;
    this.#schedule();
    this.#changed();
  }

  setSkipIdle(on: boolean): void {
    const recorded = this.#toRecorded(this.#position());
    this.#skipIdle = on;
    this.#times = this.#playbackTimes();
    this.#base = this.#toPlayback(recorded);
    this.#since = Date.now();
    this.#schedule();
    this.#changed();
  }

  /** Writes everything up to `ms` at once, in the size of that time, and plays on from there if it was playing. */
  seek(ms: number): void {
    this.#seekTo(Math.min(Math.max(ms, 0), this.#duration()));
    this.#schedule();
    this.#changed();
  }

  state(): PlayerState {
    return {
      playing: this.#playing,
      positionMs: this.#position(),
      durationMs: this.#duration(),
      speed: this.#speed,
      skipIdle: this.#skipIdle,
      finished: this.#finished,
    };
  }

  dispose(): void {
    this.#playing = false;
    this.#clear();
  }

  #seekTo(ms: number): void {
    const { events } = this.#recording;
    let count = 0;
    while (count < events.length && this.#times[count] <= ms) count += 1;
    const before = events.slice(0, count);
    const size = before.findLast((event) => event.kind === "resize") ?? events.find((event) => event.kind === "resize");
    const outputs = before.filter((event) => event.kind === "output").map((event) => event.data);
    this.#terminal.reset();
    if (size) this.#terminal.resize(size.cols!, size.rows!);
    if (outputs.length > 0) this.#terminal.write(concat(outputs));
    this.#next = count;
    this.#base = ms;
    this.#since = Date.now();
    this.#finished = false;
  }

  #schedule(): void {
    this.#clear();
    if (!this.#playing) return;
    const target = this.#times[this.#next];
    const wait = Math.max(0, (target - this.#position()) / this.#speed);
    this.#timer = setTimeout(() => this.#tick(target), wait);
  }

  #tick(target: number): void {
    this.#timer = null;
    // A late timer catches up on every event it passed, so playback keeps to the clock.
    const position = Math.max(Math.min(this.#elapsed(), this.#duration()), target);
    const { events } = this.#recording;
    while (this.#next < events.length && this.#times[this.#next] <= position) {
      const event = events[this.#next];
      if (event.kind === "output") this.#terminal.write(event.data);
      else if (event.kind === "resize") this.#terminal.resize(event.cols!, event.rows!);
      this.#next += 1;
    }
    this.#base = Math.min(position, this.#duration());
    this.#since = Date.now();
    if (this.#next >= events.length && position >= this.#duration()) {
      this.#playing = false;
      this.#finished = true;
    } else {
      this.#schedule();
    }
    this.#changed();
  }

  /** The position shown: it does not pass the next event before that event is applied. */
  #position(): number {
    if (!this.#playing) return this.#base;
    return Math.min(this.#elapsed(), this.#times[this.#next]);
  }

  /** The position on the clock alone, which a late timer may have run past events on. */
  #elapsed(): number {
    return this.#base + (Date.now() - this.#since) * this.#speed;
  }

  #rebase(): void {
    this.#base = this.#position();
    this.#since = Date.now();
  }

  #duration(): number {
    return this.#times[this.#times.length - 1];
  }

  /** The recorded times of the events and the end, from 0. */
  #recordedTimes(): number[] {
    const { events, durationMs } = this.#recording;
    const last = events.length > 0 ? events[events.length - 1].t : 0;
    return [...events.map((event) => event.t), Math.max(durationMs, last)];
  }

  #playbackTimes(): number[] {
    const recorded = this.#recordedTimes();
    if (!this.#skipIdle) return recorded;
    const times: number[] = [];
    let previous = 0;
    let at = 0;
    for (const t of recorded) {
      at += Math.min(Math.max(t - previous, 0), IDLE_CAP_MS);
      times.push(at);
      previous = t;
    }
    return times;
  }

  /** The recorded time of a playback position: the last event at or before it, and the time since. */
  #toRecorded(position: number): number {
    const recorded = this.#recordedTimes();
    const index = this.#times.findLastIndex((time) => time <= position);
    if (index < 0) return position;
    return recorded[index] + (position - this.#times[index]);
  }

  /** The playback position of a recorded time, on the current clock. */
  #toPlayback(time: number): number {
    const recorded = this.#recordedTimes();
    const index = recorded.findLastIndex((t) => t <= time);
    if (index < 0) return Math.min(time, this.#times[0]);
    const next = index + 1 < this.#times.length ? this.#times[index + 1] : this.#times[index];
    return Math.min(this.#times[index] + (time - recorded[index]), next);
  }

  #clear(): void {
    if (this.#timer !== null) clearTimeout(this.#timer);
    this.#timer = null;
  }

  #changed(): void {
    this.#onChange(this.state());
  }
}

function concat(parts: Uint8Array[]): Uint8Array {
  const all = new Uint8Array(parts.reduce((total, part) => total + part.length, 0));
  let at = 0;
  for (const part of parts) {
    all.set(part, at);
    at += part.length;
  }
  return all;
}
