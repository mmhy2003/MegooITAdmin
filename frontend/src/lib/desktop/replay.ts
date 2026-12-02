import type { SessionRecording } from "guacamole-common-js";
import { loadGuacamole } from "@/lib/desktop/guacamole";
import { RECORDING_MARKER } from "@/lib/desktop/protocol";
import type { DisplayLike } from "@/lib/desktop/session";
import { fetchRecording } from "@/lib/remote-sessions";

/**
 * The replay of a desktop. The replay route streams the recording as one Guacamole dump that ends with
 * RECORDING_MARKER; a dump without it was cut short (a missing or unreadable piece) and plays only up to there.
 * `Guacamole.SessionRecording` reads the dump from a Blob and plays it on its own display.
 */

/** A desktop's recording, without its end marker; `complete` says the marker was there. */
export type DesktopRecording = { blob: Blob; complete: boolean };

const MARKER = new TextEncoder().encode(RECORDING_MARKER);

function endsWithMarker(bytes: Uint8Array): boolean {
  if (bytes.length < MARKER.length) return false;
  const start = bytes.length - MARKER.length;
  return MARKER.every((byte, i) => bytes[start + i] === byte);
}

/** The decrypted recording of an ended desktop; refusals throw as fetchRecording's do. */
export async function fetchDesktopRecording(
  id: string,
  onProgress?: (loaded: number) => void,
): Promise<DesktopRecording> {
  const bytes = await fetchRecording(id, onProgress);
  const complete = endsWithMarker(bytes);
  const dump = bytes.slice(0, complete ? bytes.length - MARKER.length : bytes.length);
  return { blob: new Blob([dump]), complete };
}

/** What a player uses of a `Guacamole.SessionRecording`. */
export type RecordingLike = Pick<
  SessionRecording,
  | "onload"
  | "onerror"
  | "onprogress"
  | "onplay"
  | "onpause"
  | "onseek"
  | "isPlaying"
  | "getPosition"
  | "getDuration"
  | "play"
  | "pause"
  | "seek"
  | "abort"
> & { getDisplay(): DisplayLike };

/** The part of the Guacamole module a player needs, so tests can give a stub recording. */
export type RecordingModule = { SessionRecording: new (source: Blob) => RecordingLike };

/** Plays one recording. Times are in milliseconds from its start. */
export type ReplayPlayer = {
  readonly display: DisplayLike;
  play(): void;
  pause(): void;
  seek(ms: number): void;
  playing(): boolean;
  duration(): number;
  position(): number;
  /** The whole Blob was read. */
  onload: (() => void) | null;
  /** More of the Blob was read: the duration so far. */
  onprogress: ((durationMs: number) => void) | null;
  /** The Blob is not a recording that can be read. */
  onerror: (() => void) | null;
  /** Playing started or stopped, or the position moved. */
  onchange: (() => void) | null;
  /** Stops reading and playing. */
  dispose(): void;
};

/** A player of the recording in `blob`, on a SessionRecording of the given Guacamole module. */
export function createPlayer(blob: Blob, Guacamole: RecordingModule): ReplayPlayer {
  const recording = new Guacamole.SessionRecording(blob);
  const player: ReplayPlayer = {
    display: recording.getDisplay(),
    play: () => recording.play(),
    pause: () => recording.pause(),
    seek: (ms) => recording.seek(ms),
    playing: () => recording.isPlaying(),
    duration: () => recording.getDuration(),
    position: () => recording.getPosition(),
    onload: null,
    onprogress: null,
    onerror: null,
    onchange: null,
    dispose: () => {
      recording.pause();
      recording.abort();
    },
  };
  recording.onload = () => player.onload?.();
  recording.onprogress = (duration) => player.onprogress?.(duration);
  recording.onerror = () => player.onerror?.();
  recording.onplay = () => player.onchange?.();
  recording.onpause = () => player.onchange?.();
  recording.onseek = () => player.onchange?.();
  return player;
}

/** Makes the player of a recording; tests give one on a stub SessionRecording. */
export type PlayerFactory = (blob: Blob) => Promise<ReplayPlayer>;

/** The player on guacamole-common-js, loaded on demand. */
export const loadPlayer: PlayerFactory = async (blob) => createPlayer(blob, await loadGuacamole());
