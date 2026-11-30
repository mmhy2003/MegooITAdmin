import { describe, expect, it } from "vitest";
import { readRecording } from "@/lib/recording/format";

const MAGIC = [0x4d, 0x52, 0x43, 0x31];

/** One event as the backend writes it: kind u8, t u32 BE, len u32 BE, data. */
function event(kind: string, t: number, data: number[] | string = []): number[] {
  const body = typeof data === "string" ? Array.from(new TextEncoder().encode(data)) : data;
  const head = new Uint8Array(9);
  const view = new DataView(head.buffer);
  view.setUint8(0, kind.charCodeAt(0));
  view.setUint32(1, t);
  view.setUint32(5, body.length);
  return [...head, ...body];
}

function bytes(...events: number[][]): Uint8Array {
  return new Uint8Array([...MAGIC, ...events.flat()]);
}

describe("readRecording", () => {
  it("gives the events with their time and kind, and a resize's size", () => {
    const recording = readRecording(
      bytes(event("r", 0, [0, 120, 0, 40]), event("o", 5, "$ "), event("i", 900, "ls\r"), event("e", 1200)),
    );

    expect(recording.events.map((e) => [e.t, e.kind])).toEqual([
      [0, "resize"],
      [5, "output"],
      [900, "input"],
    ]);
    expect(recording.events[0]).toMatchObject({ cols: 120, rows: 40 });
    expect(new TextDecoder().decode(recording.events[1].data)).toBe("$ ");
    expect(new TextDecoder().decode(recording.events[2].data)).toBe("ls\r");
  });

  it("is complete with the end marker, and lasts until the end's time", () => {
    const recording = readRecording(bytes(event("r", 0, [0, 80, 0, 24]), event("o", 10, "hi"), event("e", 4321)));

    expect(recording.complete).toBe(true);
    expect(recording.durationMs).toBe(4321);
    expect(recording.damagedAtMs).toBeNull();
  });

  it("is damaged at the last event's time without the end marker", () => {
    const recording = readRecording(bytes(event("r", 0, [0, 80, 0, 24]), event("o", 10, "hi"), event("o", 750, "!")));

    expect(recording.complete).toBe(false);
    expect(recording.damagedAtMs).toBe(750);
    expect(recording.durationMs).toBe(750);
    expect(recording.events).toHaveLength(3);
  });

  it("counts a truncated last event as damage, and keeps the events before it", () => {
    const whole = bytes(event("r", 0, [0, 80, 0, 24]), event("o", 10, "hi"), event("o", 500, "hello"));
    const recording = readRecording(whole.slice(0, whole.length - 2));

    expect(recording.complete).toBe(false);
    expect(recording.events.map((e) => e.t)).toEqual([0, 10]);
    expect(recording.damagedAtMs).toBe(10);
  });

  it("reads an empty recording after the magic as damaged at 0", () => {
    const recording = readRecording(bytes());

    expect(recording).toEqual({ events: [], complete: false, durationMs: 0, damagedAtMs: 0 });
  });

  it("throws not_a_recording on a bad magic", () => {
    expect(() => readRecording(new Uint8Array([0x4d, 0x52, 0x43, 0x32]))).toThrow("not_a_recording");
    expect(() => readRecording(new Uint8Array([]))).toThrow("not_a_recording");
  });
});
