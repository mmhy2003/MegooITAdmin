import type { FileWrite } from "@/lib/assistant/api";

/** A line of a diff: kept, added or deleted. */
export type DiffLine = { kind: "same" | "add" | "del"; text: string };

function linesOf(text: string): string[] {
  return text === "" ? [] : text.split("\n");
}

/** A longest-common-subsequence diff of lines, deletions before additions at each change. */
export function lineDiff(before: string, after: string): DiffLine[] {
  const a = linesOf(before);
  const b = linesOf(after);
  // common[i][j]: the length of the longest common subsequence of a[i..] and b[j..].
  const common = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      common[i][j] = a[i] === b[j] ? common[i + 1][j + 1] + 1 : Math.max(common[i + 1][j], common[i][j + 1]);
    }
  }
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      out.push({ kind: "same", text: a[i] });
      i++;
      j++;
    } else if (i < a.length && (j === b.length || common[i + 1][j] >= common[i][j + 1])) {
      out.push({ kind: "del", text: a[i] });
      i++;
    } else {
      out.push({ kind: "add", text: b[j] });
      j++;
    }
  }
  return out;
}

/** One diff per edit of a file write, or the whole content as added lines. */
export function fileWriteDiff(fw: FileWrite): DiffLine[][] {
  if (fw.edits !== null) return fw.edits.map((edit) => lineDiff(edit.old, edit.new));
  return [linesOf(fw.content ?? "").map((text) => ({ kind: "add", text }))];
}
