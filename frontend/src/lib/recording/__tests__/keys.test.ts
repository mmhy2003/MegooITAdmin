import { describe, expect, it } from "vitest";
import type { RecordingEvent } from "@/lib/recording/format";
import { typedLines, typedText } from "@/lib/recording/keys";

function utf8(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

function input(t: number, data: number[] | string): RecordingEvent {
  return { t, kind: "input", data: typeof data === "string" ? utf8(data) : new Uint8Array(data) };
}

describe("typedText", () => {
  it.each<[string, number[] | string, string]>([
    ["Enter", "ls\r", "ls⏎"],
    ["Ctrl+C", [0x03], "^C"],
    ["Tab", [0x09], "⇥"],
    ["Backspace", [0x7f], "⌫"],
    ["Up", "\x1b[A", "↑"],
    ["Down", "\x1b[B", "↓"],
    ["Right", "\x1b[C", "→"],
    ["Left", "\x1b[D", "←"],
    ["Escape alone", [0x1b], "⎋"],
    ["text", "café", "café"],
  ])("%s", (_name, data, text) => {
    expect(typedText(typeof data === "string" ? utf8(data) : new Uint8Array(data))).toBe(text);
  });
});

describe("typedLines", () => {
  it("splits after each Enter, each line at the time of its first key, and keeps the last line without Enter", () => {
    const lines = typedLines([
      { t: 0, kind: "resize", data: new Uint8Array(), cols: 80, rows: 24 },
      input(100, "l"),
      { t: 120, kind: "output", data: utf8("l") },
      input(200, "s\r"),
      input(900, "whoami\rtop"),
      input(1500, [0x03]),
    ]);

    expect(lines).toEqual([
      { t: 100, text: "ls⏎" },
      { t: 900, text: "whoami⏎" },
      { t: 900, text: "top^C" },
    ]);
  });

  it("joins a UTF-8 character split across two events", () => {
    const e = utf8("é");
    const lines = typedLines([input(10, [0x63, e[0]]), input(20, [e[1], 0x0d])]);

    expect(lines).toEqual([{ t: 10, text: "cé⏎" }]);
  });

  it("gives no lines without input", () => {
    expect(typedLines([{ t: 5, kind: "output", data: utf8("hello") }])).toEqual([]);
  });
});
