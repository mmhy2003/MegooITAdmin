"use client";

import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import type { GivenEntry } from "@/lib/assistant/api";
import { ENTRY_TYPES, type EntryType } from "@/lib/kb/api";
import { TYPE_LABELS } from "@/lib/kb/format";
import { cn } from "@/lib/utils";

const COUNTED: Record<EntryType, [one: string, more: string]> = {
  server_profile: ["profile", "profiles"],
  resolution: ["resolution", "resolutions"],
  runbook: ["runbook", "runbooks"],
  interaction_summary: ["summary", "summaries"],
};

/** The number of entries of each type there is, "1 profile, 2 resolutions". */
function countsOf(entries: GivenEntry[]): string {
  return ENTRY_TYPES.flatMap((type) => {
    const count = entries.filter((entry) => entry.type === type).length;
    return count === 0 ? [] : [`${count} ${COUNTED[type][count === 1 ? 0 : 1]}`];
  }).join(", ");
}

/** What the platform put in front of the agent before it answered a message, as one collapsed line. */
export function GivenLine({ entries }: { entries: GivenEntry[] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="text-xs text-muted-foreground">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1 rounded px-1 py-0.5 text-left hover:bg-surface-2"
      >
        <ChevronRight className={cn("size-3 shrink-0 transition-transform", open && "rotate-90")} aria-hidden />
        {`Given before the start: ${countsOf(entries)}`}
      </button>
      {open && (
        <ul className="mt-1 ml-4 divide-y divide-line rounded border border-line bg-surface-2">
          {entries.map((entry) => (
            <li key={entry.entry_id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-2 py-1">
              <Link
                href={`/knowledge-base/${entry.entry_id}`}
                className="text-cyan-ink underline underline-offset-4"
              >
                {entry.title}
              </Link>
              <span>{TYPE_LABELS[entry.type]}</span>
              <span>{`version ${entry.version}`}</span>
              {entry.servers.length > 0 && <span className="font-mono">{entry.servers.join(", ")}</span>}
              {entry.state === "unreviewed" && <span className="text-amber-ink">Not checked by a person</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
