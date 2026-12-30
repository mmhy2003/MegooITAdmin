import type { EntryType, KbEntry } from "@/lib/kb/api";

export const TYPE_LABELS: Record<EntryType, string> = {
  server_profile: "Server profile",
  resolution: "Resolution",
  runbook: "Runbook",
  interaction_summary: "Interaction summary",
};

export type Badge =
  | "VERIFIED"
  | "AI-WRITTEN"
  | "UNREVIEWED"
  | "STALE"
  | "MADE BY THE PLATFORM"
  | "FACTS OUT OF DATE"
  | `WORKED ${number}×`;

function stateBadges(entry: Pick<KbEntry, "state" | "stale">): Badge[] {
  if (entry.state === "platform") return ["MADE BY THE PLATFORM"];
  if (entry.state === "unreviewed") return ["AI-WRITTEN", "UNREVIEWED"];
  return entry.stale ? ["VERIFIED", "STALE"] : ["VERIFIED"];
}

/** An entry's badges: its state, then whether its facts are out of date and how often it worked. */
export function badgesOf(
  entry: Pick<KbEntry, "type" | "state" | "stale" | "worked_count" | "facts_out_of_date">,
): Badge[] {
  const badges = stateBadges(entry);
  if (entry.facts_out_of_date) badges.push("FACTS OUT OF DATE");
  if (entry.worked_count > 0) badges.push(`WORKED ${entry.worked_count}×`);
  return badges;
}

/** An entry's group; an interaction summary belongs to a session, so it has none, and any other is the platform's. */
export function groupLabel(entry: Pick<KbEntry, "type" | "group_name">): string {
  return entry.group_name ?? (entry.type === "interaction_summary" ? "—" : "Platform");
}

const DATE_FORMAT = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium" });

/** An instant as the person's local day, "5 Jan 2026". */
export function dateLabel(iso: string): string {
  return DATE_FORMAT.format(new Date(iso));
}
