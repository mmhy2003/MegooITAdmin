import { ApiError, apiFetch } from "@/lib/api";
import type { EntryState, EntryType } from "@/lib/kb/api";

/** Agent sessions and their proposals, as `/api/agent-sessions` and `/api/proposals` answer them. */

export type SessionState = "working" | "waiting_approval" | "idle" | "ended";
export type SessionItem = {
  id: string;
  title: string | null;
  profile_name: string;
  model: string | null;
  started_at: string;
  ended_at: string | null;
  last_message_at: string;
  state: SessionState;
};
/** A page of the person's own sessions; `next_before` reads the next one, null on the last. */
export type SessionPage = { items: SessionItem[]; next_before: string | null };
export type PickableProfile = { id: string; name: string; model: string | null };

/** A piece of evidence as stored: redacted by the vault (`redacted` markers) and masked by the scan (`masked`). */
export type EvidenceStored = {
  kind: "terminal" | "logs" | "alert";
  /** The alert an `alert` piece was built from. */
  alert_id?: string;
  server_id: string;
  server: string;
  label: string;
  text: string;
  lines: number;
  redacted: number;
  masked: number;
};
export type ToolCallAsked = { id: string; name: string; arguments: Record<string, unknown> | null };
export type UserContent = { text: string; evidence?: EvidenceStored[] };
export type AgentContent = { text: string | null; tool_calls: ToolCallAsked[] };
export type ToolContent = { call_id: string; tool: string; is_error: boolean; answer: unknown };
/** A knowledge base entry the agent was given before it started, in the version it was given. */
export type GivenEntry = {
  entry_id: string;
  version: number;
  type: EntryType;
  title: string;
  state: EntryState;
  servers: string[];
};
/** `entries` comes with the event `knowledge_given` only. */
export type NoteContent = { event: string; reason: string | null; by?: string; entries?: GivenEntry[] };
type RowBase = {
  seq: number;
  author_id: string | null;
  tool_call_id: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_microusd: number | null;
  created_at: string;
};
export type TranscriptRow =
  | (RowBase & { role: "user"; content: UserContent })
  | (RowBase & { role: "assistant"; content: AgentContent })
  | (RowBase & { role: "tool"; content: ToolContent })
  | (RowBase & { role: "system"; content: NoteContent });
/**
 * One time the platform asked the agent for a resolution. `entry_id` and `entry_title` are null without an entry, once
 * it is gone, and for a reader who may not read it.
 */
export type WriteUp = {
  id: string;
  state: "running" | "done" | "nothing_written" | "stopped" | "failed" | "skipped";
  reason: string | null;
  attempt: number;
  started_at: string;
  finished_at: string | null;
  entry_id: string | null;
  entry_title: string | null;
  entry_version: number | null;
  input_tokens: number;
  output_tokens: number;
  cost_microusd: number | null;
};
export type SessionHeader = {
  id: string;
  user_id: string;
  agent_profile_id: string | null;
  profile_name: string;
  backend: string;
  model: string | null;
  title: string | null;
  started_at: string;
  ended_at: string | null;
  turn_in_progress: boolean;
  input_tokens: number;
  output_tokens: number;
  cost_microusd: number | null;
  /** Oldest first. */
  write_ups: WriteUp[];
};
export type AgentSession = SessionHeader & { messages: TranscriptRow[] };

/**
 * What a person attaches to a message: terminal text of their own SSH session, log lines of a server, or an alert,
 * whose text the API builds from the alert itself.
 */
export type EvidenceIn =
  | { kind: "terminal"; remote_session_id: string; text: string }
  | { kind: "logs"; server_id: string; label: string; text: string }
  | { kind: "alert"; alert_id: string };
export type FindingKind = "private_key" | "token" | "assignment" | "url_password" | "auth_header";
/** Secret-like text the API found in a message, in UTF-16 code units as JavaScript counts a string. */
export type Finding = { kind: FindingKind; start: number; end: number };

export type ProposalState = "waiting" | "approved" | "run" | "rejected" | "expired" | "withdrawn";
export type ProposalSummary = {
  id: string;
  tool: string;
  risk_class: string;
  server_group_id: string | null;
  server_group_name: string | null;
  servers: string[];
  step_count: number;
  state: ProposalState;
  created_at: string;
  approvers: string[];
  reader: Reader;
  /** The earliest expiry of its live approval rows. */
  expires_at: string | null;
  /** The person whose agent session made it; null when the account was removed. */
  session_person: string | null;
};
export type ProposalPage = { items: ProposalSummary[]; next_before: string | null };
/** What the reader may do with a proposal now, and if they may not approve it, why. */
export type Reader = {
  may_approve: boolean;
  may_edit: boolean;
  may_reject: boolean;
  blocked_by: "not_an_approver" | "own_session_not_allowed" | "second_approver_needed" | "server_removed" | null;
  approvals_needed: number;
  approvals_given: number;
  code_needed: boolean;
};
export type Execution = {
  id: string;
  exit_status: number | null;
  timed_out: boolean | null;
  error: string | null;
  output: string | null;
  truncated: boolean | null;
  duration_ms: number | null;
};
export type PastCommand = { approval_id: string; command: string; edited_by: string | null; created_at: string };
export type ServerApproval = {
  approval_id: string;
  server_id: string | null;
  server_name: string;
  state: string;
  approver: string | null;
  second_approver: string | null;
  rejected_by: string | null;
  reason: string | null;
  edited_by: string | null;
  expires_at: string;
  history: PastCommand[];
  execution: Execution | null;
};
export type FileWrite = {
  path: string;
  as_root: boolean;
  edits: { old: string; new: string }[] | null;
  content: string | null;
};
export type Step = {
  number: number;
  kind: string;
  command: string | null;
  file_write: FileWrite | null;
  risk_class: string;
  classification: Record<string, unknown> | null;
  flags: string[];
  secret_names: string[];
  secrets: { name: string; env_var: string | null }[];
  editable: boolean;
  servers: ServerApproval[];
};
export type Proposal = ProposalSummary & {
  steps: Step[];
  reason: string | null;
  expected_effect: string | null;
  undo: string | null;
  agent_session_id: string;
  own_session: boolean;
};
/** A message: `allow_secret_like` says its secret-like text holds no secret. */
export type SendBody = { message: string; evidence: EvidenceIn[]; allow_secret_like: boolean };

/** The person's own sessions, the newest message first, before `before` when given. */
export function listSessions(before?: string): Promise<SessionPage> {
  const query = before === undefined ? "" : `?before=${encodeURIComponent(before)}`;
  return apiFetch<SessionPage>(`/agent-sessions${query}`);
}

/** The session with its rows after `after`. */
export function readSession(id: string, after = 0): Promise<AgentSession> {
  return apiFetch<AgentSession>(`/agent-sessions/${id}?after=${after}`);
}

export function listProfiles(): Promise<PickableProfile[]> {
  return apiFetch<PickableProfile[]>("/agent-sessions/profiles");
}

/** A 422 refusal reads with `secretLikeOf`. */
export function startSession(profileId: string, body: SendBody): Promise<AgentSession> {
  return apiFetch<AgentSession>("/agent-sessions", { body: { agent_profile_id: profileId, ...body } });
}

/** A 422 refusal reads with `secretLikeOf`. */
export function sendMessage(id: string, body: SendBody): Promise<AgentSession> {
  return apiFetch<AgentSession>(`/agent-sessions/${id}/messages`, { body });
}

export function stopTurn(id: string): Promise<AgentSession> {
  return apiFetch<AgentSession>(`/agent-sessions/${id}/stop`, { method: "POST" });
}

export function endSession(id: string): Promise<AgentSession> {
  return apiFetch<AgentSession>(`/agent-sessions/${id}/end`, { method: "POST" });
}

export type ProposalFilters = {
  waiting?: boolean;
  state?: ProposalState;
  server_group_id?: string;
  before?: string;
  limit?: number;
};

/** One page of the proposals the person may read, newest first; the filters not given stay out of the query. */
export function listProposals(filters: ProposalFilters): Promise<ProposalPage> {
  const params = new URLSearchParams();
  for (const key of ["waiting", "state", "server_group_id", "before", "limit"] as const) {
    const value = filters[key];
    if (value !== undefined) params.set(key, String(value));
  }
  const query = params.toString();
  return apiFetch<ProposalPage>(query === "" ? "/proposals" : `/proposals?${query}`);
}

export function readProposal(id: string): Promise<Proposal> {
  return apiFetch<Proposal>(`/proposals/${id}`);
}

/** Approves all of a proposal, with an authenticator code when its rule asks for one. */
export function approveProposal(id: string, code: string | null): Promise<Proposal> {
  return apiFetch<Proposal>(`/proposals/${id}/approve`, { body: code === null ? {} : { code } });
}

/** Changes a run_command step's command before approving; a forbidden one reads with `forbiddenRuleOf`. */
export function editCommand(id: string, step: number, command: string): Promise<Proposal> {
  return apiFetch<Proposal>(`/proposals/${id}/steps/${step}/command`, { body: { command } });
}

/** Rejects all of a proposal; the agent is told the reason. */
export function rejectProposal(id: string, reason: string): Promise<Proposal> {
  return apiFetch<Proposal>(`/proposals/${id}/reject`, { body: { reason } });
}

/** Tells the backend a waiting proposal's card is on the person's screen; it records the first time only. */
export function reportViewed(id: string): Promise<void> {
  return apiFetch<void>(`/proposals/${id}/viewed`, { method: "POST" });
}

/** The object `detail` of a 422 refusal with the given reason, or null. */
function refusalOf(e: unknown, reason: string): Record<string, unknown> | null {
  if (!(e instanceof ApiError) || e.status !== 422) return null;
  const detail = e.body.detail;
  if (detail === null || typeof detail !== "object" || Array.isArray(detail)) return null;
  const fields = detail as Record<string, unknown>;
  return fields.reason === reason ? fields : null;
}

/** The findings of a message refused as secret-like, or null for any other error. */
export function secretLikeOf(e: unknown): Finding[] | null {
  const refusal = refusalOf(e, "secret_like");
  return refusal !== null && Array.isArray(refusal.findings) ? (refusal.findings as Finding[]) : null;
}

/** The rule that forbids an edited command, or null for any other error. */
export function forbiddenRuleOf(e: unknown): string | null {
  const refusal = refusalOf(e, "forbidden");
  return refusal !== null && typeof refusal.rule === "string" ? refusal.rule : null;
}
