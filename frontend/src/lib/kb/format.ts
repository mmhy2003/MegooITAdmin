import type { EntryType, KbEntry } from "@/lib/kb/api";

export const TYPE_LABELS: Record<EntryType, string> = {
  server_profile: "Server profile",
  resolution: "Resolution",
  runbook: "Runbook",
  interaction_summary: "Interaction summary",
};

export type Badge = "VERIFIED" | "AI-WRITTEN" | "UNREVIEWED" | "STALE";

/** An entry's state badges; an interaction summary is never waiting for review, so it is AI-written alone. */
export function badgesOf(entry: Pick<KbEntry, "type" | "state" | "stale">): Badge[] {
  if (entry.state === "unreviewed") {
    return entry.type === "interaction_summary" ? ["AI-WRITTEN"] : ["AI-WRITTEN", "UNREVIEWED"];
  }
  return entry.stale ? ["VERIFIED", "STALE"] : ["VERIFIED"];
}

const DATE_FORMAT = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium" });

/** An instant as the person's local day, "5 Jan 2026". */
export function dateLabel(iso: string): string {
  return DATE_FORMAT.format(new Date(iso));
}
