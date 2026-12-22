import { DiffLines } from "@/components/assistant/file-diff";
import { lineDiff } from "@/lib/assistant/diff";

/** The line diff of two versions' bodies: removed lines with "-", added ones with "+", in monospace. */
export function VersionDiff({ before, after }: { before: string; after: string }) {
  return <DiffLines testId="version-diff" lines={lineDiff(before, after)} />;
}
