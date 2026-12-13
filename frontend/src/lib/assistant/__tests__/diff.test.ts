import { describe, expect, it } from "vitest";
import { fileWriteDiff, lineDiff } from "@/lib/assistant/diff";

describe("lineDiff", () => {
  it("keeps identical text as same lines", () => {
    expect(lineDiff("a\nb", "a\nb")).toEqual([
      { kind: "same", text: "a" },
      { kind: "same", text: "b" },
    ]);
  });

  it("shows one changed line as a deletion then an addition", () => {
    expect(lineDiff("a\nb\nc", "a\nB\nc")).toEqual([
      { kind: "same", text: "a" },
      { kind: "del", text: "b" },
      { kind: "add", text: "B" },
      { kind: "same", text: "c" },
    ]);
  });

  it("shows an added tail as additions", () => {
    expect(lineDiff("a", "a\nb\nc")).toEqual([
      { kind: "same", text: "a" },
      { kind: "add", text: "b" },
      { kind: "add", text: "c" },
    ]);
  });

  it("adds every line after an empty before", () => {
    expect(lineDiff("", "x\ny")).toEqual([
      { kind: "add", text: "x" },
      { kind: "add", text: "y" },
    ]);
  });
});

describe("fileWriteDiff", () => {
  it("answers one diff per edit", () => {
    const diffs = fileWriteDiff({
      path: "/etc/app.conf",
      as_root: true,
      edits: [
        { old: "port=80", new: "port=8080" },
        { old: "a\nb", new: "a" },
      ],
      content: null,
    });
    expect(diffs).toEqual([
      [
        { kind: "del", text: "port=80" },
        { kind: "add", text: "port=8080" },
      ],
      [
        { kind: "same", text: "a" },
        { kind: "del", text: "b" },
      ],
    ]);
  });

  it("adds every line of a whole content", () => {
    const diffs = fileWriteDiff({ path: "/tmp/x", as_root: false, edits: null, content: "one\ntwo" });
    expect(diffs).toEqual([
      [
        { kind: "add", text: "one" },
        { kind: "add", text: "two" },
      ],
    ]);
  });
});
