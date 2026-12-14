import { apiFetch } from "@/lib/api";
import type { AuditView } from "@/lib/audit/filters";

/** The Audit page's API, `/api/audit/...`: each read answers only what the reader's scope allows. */

/** One event of the audit log, as `/api/audit/events` answers it. */
export type AuditEvent = {
  seq: number;
  time: string;
  actor: { type: string; id: string | null; name: string; details: Record<string, unknown> };
  on_behalf_of: { id: string | null; name: string | null } | null;
  action: string;
  category: string;
  target: { type: string | null; id: string | null; name: string | null } | null;
  context: Record<string, string>;
  source: { ip: string | null; user_agent: string | null; auth_method: string | null; mfa: boolean | null };
  reason: string | null;
  change: Record<string, unknown> | null;
  result: string;
  result_detail: Record<string, unknown> | null;
  risk_class: string | null;
  hash: string;
  prev_hash: string;
};

export type EventPage = { items: AuditEvent[]; next_before: string | null };

export type OutputOut = { output: string | null; truncated: boolean; exit_status: number | null };

export type ChainItem = { type: "event"; event: AuditEvent } | { type: "node"; node: ChainNode };

/** A node of the chain: an alert, an agent session, a proposal, an execution or a remote session. */
export type ChainNode = {
  kind: string;
  id: string;
  title: string;
  status: string | null;
  risk_class: string | null;
  items: ChainItem[];
};

export type ChainOut = {
  root: ChainNode | null;
  count: number;
  first_time: string | null;
  last_time: string | null;
  truncated: boolean;
};

/** One proposal of the Approvals view, summed up. */
export type StorySummary = {
  id: string;
  requested_at: string;
  profile: string | null;
  model: string | null;
  person: { id: string | null; name: string | null } | null;
  servers: string[];
  first: string | null;
  steps: number;
  risk_class: string | null;
  outcome: string;
  decided_by: string[];
  seconds_to_decision: number | null;
};

/** A proposal's whole story: its events, and what the agent did next. */
export type Story = StorySummary & {
  reason: string | null;
  expected_effect: string | null;
  undo: string | null;
  events: AuditEvent[];
  next: AuditEvent | null;
};

export type StoryPage = { items: StorySummary[]; next_before: string | null };

export type AgentSessionRow = {
  id: string;
  person: { id: string; name: string };
  profile: string;
  model: string | null;
  title: string | null;
  started_at: string;
  ended_at: string | null;
  input_tokens: number;
  output_tokens: number;
  /** Null when no message has a cost. */
  cost_microusd: number | null;
};

export type AgentSessionPage = { items: AgentSessionRow[]; next_before: string | null };

/** What the filter pickers offer: only what the reader may see. */
export type AuditOptions = {
  people: { id: string; name: string }[];
  profiles: string[];
  models: string[];
  systems: string[];
  categories: { key: string; label: string }[];
  actions: string[];
  servers: { id: string; name: string; group_id: string }[];
  groups: { id: string; name: string }[];
  tags: string[];
};

/** The longest name a saved view may have. */
export const MAX_VIEW_NAME = 80;

/** The views a saved view opens: the Sessions view has no filters to save. */
export type SavableView = Exclude<AuditView, "sessions">;

export type SavedView = {
  id: string;
  name: string;
  shared: boolean;
  owner_name: string;
  is_mine: boolean;
  /** Whether the reader replaces and deletes it: the one who saved it, or the Owner. */
  can_edit: boolean;
  view: SavableView;
  filters: Record<string, string>;
  updated_at: string;
};

export type SavedViewBody = {
  name: string;
  shared: boolean;
  view: SavableView;
  filters: Record<string, string>;
};

function withBefore(q: URLSearchParams, before?: string): string {
  const params = new URLSearchParams(q);
  if (before) params.set("before", before);
  const text = params.toString();
  return text === "" ? "" : `?${text}`;
}

/** One page of events, newest first; the server records the search. */
export function listEvents(q: URLSearchParams, before?: string): Promise<EventPage> {
  return apiFetch<EventPage>(`/audit/events${withBefore(q, before)}`);
}

export function readEvent(seq: number): Promise<AuditEvent> {
  return apiFetch<AuditEvent>(`/audit/events/${seq}`);
}

/** The output of the execution an event belongs to; 404 when it has none. */
export function readOutput(seq: number): Promise<OutputOut> {
  return apiFetch<OutputOut>(`/audit/events/${seq}/output`);
}

/** Everything that came from the event, as the tree of its top ancestor. */
export function readChain(seq: number): Promise<ChainOut> {
  return apiFetch<ChainOut>(`/audit/chain?event=${seq}`);
}

export function listStories(q: URLSearchParams, before?: string): Promise<StoryPage> {
  return apiFetch<StoryPage>(`/audit/approvals${withBefore(q, before)}`);
}

export function readStory(id: string): Promise<Story> {
  return apiFetch<Story>(`/audit/approvals/${encodeURIComponent(id)}`);
}

/** Every person's agent sessions, newest first: the Owner and Auditors only. */
export function listAgentSessions(before?: string): Promise<AgentSessionPage> {
  return apiFetch<AgentSessionPage>(`/audit/agent-sessions${withBefore(new URLSearchParams(), before)}`);
}

export function readOptions(): Promise<AuditOptions> {
  return apiFetch<AuditOptions>("/audit/options");
}

export function listSavedViews(): Promise<SavedView[]> {
  return apiFetch<SavedView[]>("/audit/views");
}

export function createSavedView(body: SavedViewBody): Promise<SavedView> {
  return apiFetch<SavedView>("/audit/views", { body });
}

export function updateSavedView(id: string, body: SavedViewBody): Promise<SavedView> {
  return apiFetch<SavedView>(`/audit/views/${id}`, { method: "PUT", body });
}

export function deleteSavedView(id: string): Promise<void> {
  return apiFetch<void>(`/audit/views/${id}`, { method: "DELETE" });
}
