"use client";

import { ChevronRight, ShieldX } from "lucide-react";
import { useState } from "react";
import type { ToolCallAsked, ToolContent } from "@/lib/assistant/api";
import { cn } from "@/lib/utils";

/** A tool call that touches no server, as one collapsed line, and a call the platform blocked, as a pink line. */

const BOX = "overflow-x-auto rounded border border-line bg-surface-2 p-2 font-mono";

function pretty(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

export function ToolLine({ call, answer }: { call: ToolCallAsked; answer: ToolContent | null }) {
  const [open, setOpen] = useState(false);
  const failed = answer?.is_error ?? false;
  return (
    <div data-testid="tool-line" className={cn("text-xs", failed ? "text-pink-ink" : "text-muted-foreground")}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1 rounded px-1 py-0.5 hover:bg-surface-2"
      >
        <ChevronRight className={cn("size-3 transition-transform", open && "rotate-90")} aria-hidden />
        <span className="font-mono">{call.name}</span>
        {answer === null && <span>Running</span>}
        {failed && <span>Failed</span>}
      </button>
      {open && (
        <div className="mt-1 ml-4 flex flex-col gap-1">
          <pre data-testid="tool-arguments" className={BOX}>
            {pretty(call.arguments ?? {})}
          </pre>
          {answer !== null && (
            <pre data-testid="tool-answer" className={BOX}>
              {pretty(answer.answer)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

export function BlockedLine(
  { call, reason, rule, server }: { call: ToolCallAsked; reason: string; rule: string | null; server: string | null },
) {
  return (
    <p data-testid="blocked-line" className="flex flex-wrap items-center gap-1 text-xs text-pink-ink">
      <ShieldX className="size-3" aria-hidden />
      <span className="font-mono">{call.name}</span>
      {server && <span className="font-mono">on {server}</span>}
      {rule && <span className="font-mono">({rule})</span>}
      <span>{reason}</span>
    </p>
  );
}
