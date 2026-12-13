import type { FileWrite } from "@/lib/assistant/api";
import { type DiffLine, fileWriteDiff } from "@/lib/assistant/diff";
import { cn } from "@/lib/utils";

/** A line diff drawn in the theme's colours, and the diff of a file a write_file step would write. */

const SIGN: Record<DiffLine["kind"], string> = { same: " ", add: "+", del: "-" };
const LINE: Record<DiffLine["kind"], string> = {
  same: "",
  add: "bg-green/10 text-green-ink",
  del: "bg-pink/10 text-pink-ink",
};

export function DiffLines({ lines, testId }: { lines: DiffLine[]; testId?: string }) {
  return (
    <pre
      data-testid={testId}
      className="overflow-x-auto rounded border border-line bg-surface-2 py-1 font-mono text-xs"
    >
      {lines.map((line, i) => (
        <div key={i} data-kind={line.kind} className={cn("px-2", LINE[line.kind])}>
          <span aria-hidden className="select-none">
            {SIGN[line.kind]}{" "}
          </span>
          <span>{line.text}</span>
        </div>
      ))}
    </pre>
  );
}

export function FileDiff({ fileWrite }: { fileWrite: FileWrite }) {
  return (
    <div data-testid="file-diff" className="flex flex-col gap-1">
      <p className="flex items-center gap-2 text-xs">
        <span className="font-mono">{fileWrite.path}</span>
        {fileWrite.as_root && <span className="text-muted-foreground">as root</span>}
      </p>
      {fileWriteDiff(fileWrite).map((lines, i) => (
        <DiffLines key={i} lines={lines} />
      ))}
    </div>
  );
}
