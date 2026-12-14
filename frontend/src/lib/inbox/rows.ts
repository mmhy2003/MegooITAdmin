import { STATE_LABELS } from "@/components/assistant/approval-card";
import type { ProposalSummary, Reader } from "@/lib/assistant/api";

const BLOCKED_TEXTS: Record<NonNullable<Reader["blocked_by"]>, string> = {
  second_approver_needed: "You approved: a second approver is needed",
  own_session_not_allowed: "Your own session: another approver decides",
  not_an_approver: "Waiting for an approver",
  server_removed: "A server was removed",
};

/** A waiting proposal whose time has passed, before the sweeper marks it expired. */
export function isLapsed(item: ProposalSummary, now: Date): boolean {
  return item.state === "waiting" && item.expires_at !== null && Date.parse(item.expires_at) <= now.getTime();
}

/** What a row waits for, or the state it ended in. */
export function rowStatus(item: ProposalSummary, now: Date): string {
  if (item.state === "waiting") {
    if (isLapsed(item, now)) return "Expired";
    if (item.reader.may_approve) return "Needs you";
    if (item.reader.blocked_by !== null) return BLOCKED_TEXTS[item.reader.blocked_by];
  }
  return STATE_LABELS[item.state];
}

/** The waiting rows without the lapsed ones: those the reader may approve first, each half newest first. */
export function waitingRows(items: ProposalSummary[], now: Date): ProposalSummary[] {
  const live = items
    .filter((item) => !isLapsed(item, now))
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
  return [...live.filter((item) => item.reader.may_approve), ...live.filter((item) => !item.reader.may_approve)];
}

export function rowTitle(item: ProposalSummary): string {
  return `${item.tool} on ${item.servers.join(", ")}`;
}

export function rowMeta(item: ProposalSummary): string {
  return `${item.server_group_name ?? "No group"} · for ${item.session_person ?? "a removed account"}`;
}
