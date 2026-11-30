import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Recording, RecordingEvent } from "@/lib/recording/format";
import { IDLE_CAP_MS, RecordingPlayer, type PlayerState } from "@/lib/recording/player";
import { StubViewTerminal } from "@/lib/terminal/__tests__/stub-terminal";

const encoder = new TextEncoder();

function output(t: number, text: string): RecordingEvent {
  return { t, kind: "output", data: encoder.encode(text) };
}

function input(t: number, text: string): RecordingEvent {
  return { t, kind: "input", data: encoder.encode(text) };
}

function resize(t: number, cols: number, rows: number): RecordingEvent {
  return { t, kind: "resize", data: new Uint8Array([0, cols, 0, rows]), cols, rows };
}

function recording(events: RecordingEvent[], durationMs: number, complete = true): Recording {
  return { events, complete, durationMs, damagedAtMs: complete ? null : durationMs };
}

/** A session of a prompt, a typed command and its answer, then a 10 s gap and more output. */
const SESSION = recording(
  [
    resize(0, 100, 30),
    output(100, "$ "),
    input(500, "ls\r"),
    output(600, "a b\r\n"),
    output(10_600, "later"),
    resize(10_700, 120, 40),
    output(10_800, "!"),
  ],
  11_000,
);

function setup(rec: Recording = SESSION) {
  const terminal = new StubViewTerminal();
  const onChange = vi.fn<(state: PlayerState) => void>();
  const player = new RecordingPlayer(terminal, rec, onChange);
  return { terminal, onChange, player };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("RecordingPlayer", () => {
  it("takes the first recorded size and writes nothing until it plays", () => {
    const { terminal, player } = setup();

    expect(terminal.resizes).toEqual([[100, 30]]);
    expect(terminal.written).toEqual([]);
    expect(player.state()).toEqual({
      playing: false,
      positionMs: 0,
      durationMs: 11_000,
      speed: 1,
      skipIdle: false,
      finished: false,
    });
  });

  it("writes each output when the clock reaches it, and finishes at the end", () => {
    const { terminal, player } = setup();
    player.play();
    expect(player.state().playing).toBe(true);

    vi.advanceTimersByTime(99);
    expect(terminal.text()).toBe("");
    vi.advanceTimersByTime(1);
    expect(terminal.text()).toBe("$ ");
    vi.advanceTimersByTime(500);
    expect(terminal.text()).toBe("$ a b\r\n");
    expect(player.state().positionMs).toBe(600);
    vi.advanceTimersByTime(10_000);
    expect(terminal.text()).toBe("$ a b\r\nlater");
    vi.advanceTimersByTime(200);
    expect(terminal.text()).toBe("$ a b\r\nlater!");
    expect(terminal.resizes.at(-1)).toEqual([120, 40]);
    expect(player.state().finished).toBe(false);

    vi.advanceTimersByTime(200);
    expect(player.state()).toMatchObject({ playing: false, finished: true, positionMs: 11_000 });
  });

  it("catches up in one tick on every event it passed while its timer was late", () => {
    const { terminal, onChange, player } = setup();
    player.play();
    onChange.mockClear();
    vi.setSystemTime(Date.now() + 10_650);
    vi.advanceTimersByTime(0);

    expect(terminal.text()).toBe("$ a b\r\nlater");
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(player.state().positionMs).toBe(10_650);
  });

  it("never writes what was typed", () => {
    const { terminal, player } = setup();
    player.play();
    vi.advanceTimersByTime(20_000);

    expect(terminal.text()).not.toContain("ls");
  });

  it("stops writing on pause, and plays on from the same place", () => {
    const { terminal, player } = setup();
    player.play();
    vi.advanceTimersByTime(300);
    player.pause();

    expect(player.state()).toMatchObject({ playing: false, positionMs: 300 });
    vi.advanceTimersByTime(5_000);
    expect(terminal.text()).toBe("$ ");
    expect(player.state().positionMs).toBe(300);

    player.play();
    vi.advanceTimersByTime(299);
    expect(terminal.text()).toBe("$ ");
    vi.advanceTimersByTime(1);
    expect(terminal.text()).toBe("$ a b\r\n");
  });

  it("halves the waits at 2x and quarters them at 4x", () => {
    const { terminal, player } = setup();
    player.setSpeed(2);
    expect(player.state().speed).toBe(2);
    player.play();
    vi.advanceTimersByTime(50);
    expect(terminal.text()).toBe("$ ");
    vi.advanceTimersByTime(249);
    expect(terminal.text()).toBe("$ ");
    vi.advanceTimersByTime(1);
    expect(terminal.text()).toBe("$ a b\r\n");

    player.setSpeed(4);
    vi.advanceTimersByTime(2_499);
    expect(terminal.text()).toBe("$ a b\r\n");
    vi.advanceTimersByTime(1);
    expect(terminal.text()).toBe("$ a b\r\nlater");
  });

  it("plays a gap over the cap as the cap when idle time is skipped, and is shorter", () => {
    const { terminal, player } = setup();
    player.setSkipIdle(true);

    expect(player.state()).toMatchObject({ skipIdle: true, durationMs: 11_000 - 10_000 + IDLE_CAP_MS });
    player.play();
    vi.advanceTimersByTime(600);
    expect(terminal.text()).toBe("$ a b\r\n");
    vi.advanceTimersByTime(IDLE_CAP_MS - 1);
    expect(terminal.text()).toBe("$ a b\r\n");
    vi.advanceTimersByTime(1);
    expect(terminal.text()).toBe("$ a b\r\nlater");
  });

  it("counts a time that goes backwards as no gap when idle time is skipped", () => {
    const { terminal, player } = setup(recording([output(100, "a"), output(50, "b"), output(5_000, "c")], 5_000));
    player.setSkipIdle(true);

    expect(player.state().durationMs).toBe(100 + IDLE_CAP_MS);
    player.seek(100);
    expect(terminal.text()).toBe("ab");
  });

  it("keeps its place among the events when idle skipping changes", () => {
    const { terminal, player } = setup();
    player.play();
    vi.advanceTimersByTime(10_650);
    expect(terminal.text()).toBe("$ a b\r\nlater");

    player.setSkipIdle(true);
    expect(player.state().positionMs).toBe(600 + IDLE_CAP_MS + 50);
    vi.advanceTimersByTime(149);
    expect(terminal.text()).toBe("$ a b\r\nlater");
    vi.advanceTimersByTime(1);
    expect(terminal.text()).toBe("$ a b\r\nlater!");

    player.setSkipIdle(false);
    expect(player.state().positionMs).toBe(10_800);
  });

  it("seeks by writing everything up to the time at once, in the size of that time", () => {
    const { terminal, player } = setup();
    player.seek(10_750);

    expect(terminal.resets).toBe(1);
    expect(terminal.resizes.at(-1)).toEqual([120, 40]);
    expect(terminal.written).toHaveLength(1);
    expect(terminal.text()).toBe("$ a b\r\nlater");
    expect(player.state()).toMatchObject({ playing: false, positionMs: 10_750 });

    vi.advanceTimersByTime(1_000);
    expect(terminal.text()).toBe("$ a b\r\nlater");
  });

  it("seeks back to the first size, and plays on from there when it was playing", () => {
    const { terminal, player } = setup();
    player.play();
    vi.advanceTimersByTime(10_750);
    player.seek(200);

    expect(terminal.resizes.at(-1)).toEqual([100, 30]);
    expect(terminal.text()).toBe("$ ");
    expect(player.state()).toMatchObject({ playing: true, positionMs: 200 });
    vi.advanceTimersByTime(400);
    expect(terminal.text()).toBe("$ a b\r\n");
  });

  it("starts again from the beginning when played after it finished", () => {
    const { terminal, player } = setup();
    player.play();
    vi.advanceTimersByTime(20_000);
    player.play();

    expect(player.state()).toMatchObject({ playing: true, finished: false, positionMs: 0 });
    expect(terminal.text()).toBe("");
    vi.advanceTimersByTime(100);
    expect(terminal.text()).toBe("$ ");
  });

  it("tells of each change", () => {
    const { onChange, player } = setup();
    player.play();
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ playing: true }));
    vi.advanceTimersByTime(100);
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ positionMs: 100 }));
    player.pause();
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ playing: false }));
    player.setSpeed(4);
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ speed: 4 }));
    player.setSkipIdle(true);
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ skipIdle: true }));
    player.seek(50);
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ positionMs: 50 }));
    // play, the size at 0, the prompt at 100, pause, speed, skip idle and seek
    expect(onChange).toHaveBeenCalledTimes(7);
  });

  it("stops its clock when disposed", () => {
    const { terminal, onChange, player } = setup();
    player.play();
    onChange.mockClear();
    player.dispose();
    vi.advanceTimersByTime(20_000);

    expect(vi.getTimerCount()).toBe(0);
    expect(terminal.text()).toBe("");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("plays a damaged recording up to its last event and stops", () => {
    const { terminal, player } = setup(recording([resize(0, 80, 24), output(100, "one"), output(400, "two")], 400, false));
    player.play();
    vi.advanceTimersByTime(400);

    expect(terminal.text()).toBe("onetwo");
    expect(player.state()).toMatchObject({ playing: false, finished: true, positionMs: 400, durationMs: 400 });
    expect(vi.getTimerCount()).toBe(0);
  });
});
