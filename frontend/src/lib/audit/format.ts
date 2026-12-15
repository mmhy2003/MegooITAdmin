import type { AuditOptions } from "@/lib/audit/api";
import type { ActorType, Outcome, RangeName, Result } from "@/lib/audit/filters";

export const ACTOR_LABELS: Record<ActorType, string> = { human: "Human", agent: "AI agent", system: "System" };

export const RESULT_LABELS: Record<Result, string> = { success: "Success", failure: "Failure", error: "Error" };

export const RANGE_LABELS: Record<RangeName, string> = {
  "1h": "Last hour",
  today: "Today",
  "7d": "Last 7 days",
  custom: "Custom",
};

export const OUTCOME_LABELS: Record<Outcome, string> = {
  ran: "Ran",
  failed: "Failed",
  rejected: "Rejected",
  expired: "Expired",
  waiting: "Waiting",
};

/** The actor's type for its badge; a type the page does not know is shown as System. */
export function actorTypeOf(e: { actor: { type: string } }): ActorType {
  return Object.hasOwn(ACTOR_LABELS, e.actor.type) ? (e.actor.type as ActorType) : "system";
}

/** A category's name from the picker options, or its key when they do not name it. */
export function categoryLabel(key: string, options: Pick<AuditOptions, "categories"> | null): string {
  return options?.categories.find((category) => category.key === key)?.label ?? key;
}

export function shortId(id: string): string {
  return id.slice(0, 8);
}
