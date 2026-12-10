import { apiFetch } from "@/lib/api";

/** A group's approval policy, as `/api/server-groups/{id}/approval-policy` reads and replaces it. */

export type DestructiveApproval = "one_with_code" | "two_approvers" | "two_approvers_with_codes";
export type ApprovalPolicy = { destructive_approval: DestructiveApproval; own_session_approvals: boolean };

export const DESTRUCTIVE_LABELS: Record<DestructiveApproval, string> = {
  one_with_code: "One approver with a code",
  two_approvers: "Two approvers",
  two_approvers_with_codes: "Two approvers, each with a code",
};

export function readApprovalPolicy(groupId: string): Promise<ApprovalPolicy> {
  return apiFetch<ApprovalPolicy>(`/server-groups/${groupId}/approval-policy`);
}

/** Replaces the whole policy; one that changes nothing is refused with 409 `no_change`. */
export function saveApprovalPolicy(groupId: string, policy: ApprovalPolicy): Promise<ApprovalPolicy> {
  return apiFetch<ApprovalPolicy>(`/server-groups/${groupId}/approval-policy`, { method: "PUT", body: policy });
}

/**
 * The warning shown when the rule needs two people and fewer than two may approve in the group (its Admins and the
 * Owner), or null. An unknown count (`null`) never warns.
 */
export function approverWarning(policy: ApprovalPolicy, approverCount: number | null): string | null {
  if (approverCount === null || policy.destructive_approval === "one_with_code" || approverCount >= 2) return null;
  return "Only one person may approve here: destructive proposals will expire until you lower this setting.";
}
