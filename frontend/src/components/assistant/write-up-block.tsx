"use client";

import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { formatTime } from "@/components/profile/profile-page";
import type { WriteUp } from "@/lib/assistant/api";
import { formatCost } from "@/lib/assistant/cost";
import { cn } from "@/lib/utils";

/** Why there was no model to ask for a resolution. */
const SKIPPED: Record<string, string> = {
  token_budget: "the token budget is used up",
  profile_deleted: "the agent profile was deleted",
  person_disabled: "the person's account is disabled",
  backend_unavailable: "the agent cannot run now",
  no_model: "the profile has no model",
};

/** How a write-up stands; the title of the entry it wrote follows as a link of its own. */
function lineOf(writeUp: WriteUp): string {
  switch (writeUp.state) {
    case "running":
      return "Writing down what fixed this…";
    case "done":
      return "Wrote a resolution";
    case "nothing_written":
      return "Nothing worth keeping was found.";
    case "stopped":
      return "Stopped for your message. It comes again later.";
    case "failed":
      return writeUp.attempt === 1 ? "The write-up failed. It is tried once more." : "The write-up failed.";
    case "skipped": {
      const reason = writeUp.reason ?? "";
      return `No write-up: ${Object.hasOwn(SKIPPED, reason) ? SKIPPED[reason] : reason}`;
    }
  }
}

/** One time the platform asked the agent to write down its fix: a line, with when it ran and what it used behind it. */
export function WriteUpBlock({ writeUp }: { writeUp: WriteUp }) {
  const [open, setOpen] = useState(false);
  const failed = writeUp.state === "failed";
  const written = writeUp.state === "done" && writeUp.entry_id !== null;
  return (
    <div
      data-testid="write-up"
      className={cn(
        "rounded-md border border-line bg-surface-2 px-2 py-1 text-xs",
        failed ? "text-pink-ink" : "text-muted-foreground",
      )}
    >
      <div className="flex flex-wrap items-center gap-x-1">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex items-center gap-1 rounded px-1 py-0.5 text-left hover:bg-surface"
        >
          <ChevronRight className={cn("size-3 shrink-0 transition-transform", open && "rotate-90")} aria-hidden />
          {lineOf(writeUp)}
          {written && ": "}
        </button>
        {written && (
          <Link href={`/knowledge-base/${writeUp.entry_id}`} className="text-cyan-ink underline underline-offset-4">
            {writeUp.entry_title}
          </Link>
        )}
      </div>
      {open && (
        <div data-testid="write-up-details" className="mt-1 ml-5 flex flex-wrap gap-x-3 gap-y-1">
          <span>{`Started ${formatTime(writeUp.started_at)}`}</span>
          {writeUp.finished_at !== null && <span>{`Ended ${formatTime(writeUp.finished_at)}`}</span>}
          {writeUp.entry_version !== null && <span>{`Version ${writeUp.entry_version}`}</span>}
          <span className="font-mono">
            {writeUp.input_tokens} in · {writeUp.output_tokens} out
            {writeUp.cost_microusd !== null && <> · {formatCost(writeUp.cost_microusd)}</>}
          </span>
          {failed && writeUp.reason !== null && (
            <span>
              Reason: <span className="font-mono">{writeUp.reason}</span>
            </span>
          )}
        </div>
      )}
    </div>
  );
}
