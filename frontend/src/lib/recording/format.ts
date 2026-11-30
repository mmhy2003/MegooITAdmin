/**
 * Reads the stream of `GET /api/remote-sessions/{id}/recording`: `MRC1`, then events of kind u8, time u32 BE,
 * length u32 BE and data, ending with an end event. A recording without the end event, or with a cut last event,
 * is damaged: the events before the damage are kept.
 */

export type RecordingEvent = {
  t: number;
  kind: "output" | "input" | "resize";
  data: Uint8Array;
  cols?: number;
  rows?: number;
};
export type Recording = { events: RecordingEvent[]; complete: boolean; durationMs: number; damagedAtMs: number | null };

const MAGIC = [0x4d, 0x52, 0x43, 0x31];
const HEAD = 9;
const KINDS: Record<number, RecordingEvent["kind"]> = { 0x6f: "output", 0x69: "input", 0x72: "resize" };
const END = 0x65;

/** The events of a recording; throws `Error("not_a_recording")` when it does not start with `MRC1`. */
export function readRecording(bytes: Uint8Array): Recording {
  if (bytes.length < MAGIC.length || MAGIC.some((b, i) => bytes[i] !== b)) throw new Error("not_a_recording");
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const events: RecordingEvent[] = [];
  let at = MAGIC.length;
  while (at + HEAD <= bytes.length) {
    const code = view.getUint8(at);
    const t = view.getUint32(at + 1);
    const length = view.getUint32(at + 5);
    const start = at + HEAD;
    if (start + length > bytes.length) break;
    if (code === END) return { events, complete: true, durationMs: t, damagedAtMs: null };
    const kind = KINDS[code];
    if (kind === undefined) break;
    const data = bytes.subarray(start, start + length);
    if (kind === "resize") {
      if (length < 4) break;
      events.push({ t, kind, data, cols: view.getUint16(start), rows: view.getUint16(start + 2) });
    } else {
      events.push({ t, kind, data });
    }
    at = start + length;
  }
  const last = events.length > 0 ? events[events.length - 1].t : 0;
  return { events, complete: false, durationMs: last, damagedAtMs: last };
}
