/**
 * The evidence blocks of an entry's body, read as backend/app/kb/evidence.py reads them: keep the two in step.
 *
 * An evidence block is a code fence whose info string's first word is `evidence`; the rest is its label. Fences
 * follow CommonMark: up to three spaces of indentation, three or more backticks or tildes, and a closing fence of
 * the same character, at least as long, followed only by spaces or tabs. Any other fence is skipped whole, and when
 * it is never closed it runs to the end of the body.
 */

/** The redactor's markers and the secret-like marker. */
export const MARKER_PATTERN = /\[REDACTED:[A-Za-z0-9_.-]+\]|\[SECRET-LIKE\]/g;

// `[^\n]` rather than `.`, which in JavaScript also stops at a carriage return, unlike the backend's.
const OPENING = /^ {0,3}(`{3,}|~{3,})([^\n]*)$/;
const EVIDENCE = /^evidence(?:[ \t]([^\n]*))?$/;

export type EvidenceBlock = {
  /** The info string after the word `evidence`, trimmed. */
  label: string;
  /** The lines between the fences, joined by \n. */
  text: string;
  /** The 0-based lines of the opening and the closing fence. */
  startLine: number;
  endLine: number;
};

function longestBacktickRun(text: string): number {
  return Math.max(0, ...(text.match(/`+/g) ?? []).map((run) => run.length));
}

/** The fence that wraps the text: longer than any run of backticks in it, so the text cannot close it. */
export function fenceFor(text: string): string {
  return "`".repeat(Math.max(3, longestBacktickRun(text) + 1));
}

/** The text as an evidence block with its label. */
export function wrapEvidence(text: string, label: string): string {
  const fence = fenceFor(text);
  return `${fence}evidence${label ? ` ${label}` : ""}\n${text}\n${fence}`;
}

/** Whether an info string opens an evidence block, and its label. */
export function splitInfo(info: string): { evidence: boolean; label: string } {
  const match = EVIDENCE.exec(info.trim());
  return match ? { evidence: true, label: (match[1] ?? "").trim() } : { evidence: false, label: "" };
}

type Fence = { info: string; startLine: number; endLine: number | null };

function* fences(lines: string[]): Generator<Fence> {
  let i = 0;
  while (i < lines.length) {
    const opening = OPENING.exec(lines[i]);
    if (opening === null || (opening[1][0] === "`" && opening[2].includes("`"))) {
      i += 1;
      continue;
    }
    const fence = opening[1];
    const closing = new RegExp(`^ {0,3}\\${fence[0]}{${fence.length},}[ \\t]*$`);
    const end = lines.findIndex((line, j) => j > i && closing.test(line));
    yield { info: opening[2].trim(), startLine: i, endLine: end === -1 ? null : end };
    if (end === -1) return;
    i = end + 1;
  }
}

/** The closed evidence blocks of a body, in order. */
export function evidenceBlocks(body: string): EvidenceBlock[] {
  const lines = body.split("\n");
  const blocks: EvidenceBlock[] = [];
  for (const fence of fences(lines)) {
    const info = splitInfo(fence.info);
    if (fence.endLine === null || !info.evidence) continue;
    blocks.push({
      label: info.label,
      text: lines.slice(fence.startLine + 1, fence.endLine).join("\n"),
      startLine: fence.startLine,
      endLine: fence.endLine,
    });
  }
  return blocks;
}
