import { describe, expect, it } from "vitest";
import { evidenceBlocks, fenceFor, MARKER_PATTERN, splitInfo, wrapEvidence } from "@/lib/kb/evidence";

describe("fenceFor", () => {
  it("is three backticks for text without a run of them", () => {
    expect(fenceFor("a")).toBe("```");
    expect(fenceFor("a `b` c")).toBe("```");
  });

  it("is one backtick longer than the longest run in the text", () => {
    expect(fenceFor("x ``` y")).toBe("````");
    expect(fenceFor("`````")).toBe("``````");
    expect(fenceFor("``` and ````` and ``")).toBe("``````");
  });
});

describe("wrapEvidence", () => {
  it("wraps the text in an evidence fence with its label", () => {
    expect(wrapEvidence("out", "db-01 · df")).toBe("```evidence db-01 · df\nout\n```");
  });

  it("writes no trailing space when the label is empty", () => {
    expect(wrapEvidence("out", "")).toBe("```evidence\nout\n```");
  });

  it("uses a fence longer than the text's backticks, so the text cannot close it", () => {
    const text = "```\ninner\n```";
    const wrapped = wrapEvidence(text, "x");
    expect(wrapped).toBe("````evidence x\n```\ninner\n```\n````");
    expect(evidenceBlocks(wrapped)).toEqual([{ label: "x", text, startLine: 0, endLine: 4 }]);
  });
});

describe("splitInfo", () => {
  it("reads the label after the word evidence", () => {
    expect(splitInfo("evidence db-01 x")).toEqual({ evidence: true, label: "db-01 x" });
    expect(splitInfo("evidence")).toEqual({ evidence: true, label: "" });
    expect(splitInfo("  evidence   a b  ")).toEqual({ evidence: true, label: "a b" });
  });

  it("is not evidence when the first word is another", () => {
    expect(splitInfo("evidences")).toEqual({ evidence: false, label: "" });
    expect(splitInfo("py")).toEqual({ evidence: false, label: "" });
    expect(splitInfo("Evidence x")).toEqual({ evidence: false, label: "" });
    expect(splitInfo("")).toEqual({ evidence: false, label: "" });
  });
});

describe("MARKER_PATTERN", () => {
  it("finds the redactor's markers and the secret-like marker", () => {
    const text = "user [REDACTED:DB_PASSWORD] key [SECRET-LIKE] at [REDACTED:a.b-c_1] not [REDACTED:] [redacted:X]";
    expect(text.match(MARKER_PATTERN)).toEqual(["[REDACTED:DB_PASSWORD]", "[SECRET-LIKE]", "[REDACTED:a.b-c_1]"]);
  });
});

// A copy of CASES in backend/tests/kb/test_evidence.py: both parsers must read a fence the same way.
// (name, body, [(label, text)])
const CASES: [string, string, [string, string][]][] = [
  ["backtick fence with a label",
    "Before\n```evidence db-01 · journalctl -u nginx\nnginx: [emerg] bind() failed\nline two\n```\nAfter",
    [["db-01 · journalctl -u nginx", "nginx: [emerg] bind() failed\nline two"]]],
  ["tilde fence",
    "~~~evidence web-02\nout\n~~~",
    [["web-02", "out"]]],
  ["a longer backtick fence holds a line of three backticks",
    "````evidence x\n```\ninner\n```\n````",
    [["x", "```\ninner\n```"]]],
  ["evidence without a label",
    "```evidence\nout\n```",
    [["", "out"]]],
  ["a label's spaces are stripped",
    "```  evidence   a b  \nout\n```",
    [["a b", "out"]]],
  ["evidences is not a block",
    "```evidences\nout\n```",
    []],
  ["Evidence is not a block",
    "```Evidence\nout\n```",
    []],
  ["an evidence fence inside another fence is not a block",
    "````md\n```evidence x\nout\n```\n````",
    []],
  ["an evidence fence after a closed other fence is a block",
    "```py\nprint(1)\n```\n```evidence x\nout\n```",
    [["x", "out"]]],
  ["two blocks in one body",
    "```evidence a\none\n```\ntext\n~~~evidence b\ntwo\n~~~",
    [["a", "one"], ["b", "two"]]],
  ["three spaces of indentation open and close a fence",
    "   ```evidence x\nout\n   ```",
    [["x", "out"]]],
  ["four spaces of indentation are no fence",
    "    ```evidence x\nout\n    ```",
    []],
  ["a shorter closing fence does not close",
    "````evidence x\nout\n```\nmore\n````",
    [["x", "out\n```\nmore"]]],
  ["a closing fence of the other character does not close",
    "```evidence x\nout\n~~~\n```",
    [["x", "out\n~~~"]]],
  ["a closing fence followed by text does not close",
    "```evidence x\nout\n``` no\n```",
    [["x", "out\n``` no"]]],
  ["a closing fence may be followed by spaces",
    "```evidence x\nout\n```   ",
    [["x", "out"]]],
  ["a backtick fence whose info holds a backtick is no fence",
    "```evidence `x`\nout\n```",
    []],
  ["a tilde fence's info may hold a backtick",
    "~~~evidence `x`\nout\n~~~",
    [["`x`", "out"]]],
  ["an empty block",
    "```evidence x\n```",
    [["x", ""]]],
  ["two backticks are no fence",
    "``evidence x\nout\n``",
    []],
];

describe("evidenceBlocks", () => {
  it.each(CASES)("%s", (_name, body, expected) => {
    expect(evidenceBlocks(body).map((block) => [block.label, block.text])).toEqual(expected);
  });

  it("knows the lines of a block's fences", () => {
    expect(evidenceBlocks("intro\n\n```evidence x\na\nb\n```\nend")).toEqual([
      { label: "x", text: "a\nb", startLine: 2, endLine: 5 },
    ]);
  });

  it("finds no block in an unclosed evidence fence", () => {
    expect(evidenceBlocks("```evidence x\nline")).toEqual([]);
  });
});
