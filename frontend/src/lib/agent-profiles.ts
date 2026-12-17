import { apiFetch } from "@/lib/api";

/** An agent profile, as GET /api/agent-profiles answers it (never the provider key), and the answer of its Test. */
export type AgentProfile = {
  id: string;
  name: string;
  backend: string;
  /** The ACP agent's name on the launcher's agent list; null for a LiteLLM profile. */
  agent: string | null;
  model: string | null;
  api_base: string | null;
  key_set: boolean;
  key_changed_at: string | null;
  system_instructions: string | null;
  timeout_seconds: number | null;
  max_commands: number | null;
  token_budget: number | null;
  groups_allowed: number;
  groups_total: number;
  created_at: string;
  updated_at: string;
};

/** An ACP agent a profile may run: what it speaks to the model relay and the version its agent image pins. */
export type AcpAgent = {
  name: string;
  label: string;
  api_family: string;
  api_base_example: string;
  version: string;
};

/** The ACP agents, and whether this instance runs sandboxes. */
export type AcpAgents = { sandboxes: boolean; agents: AcpAgent[] };

export function readAcpAgents(): Promise<AcpAgents> {
  return apiFetch<AcpAgents>("/agent-profiles/agents");
}

/** Each API family's name, as the provider calls it. */
export const API_FAMILY_TEXT: Record<string, string> = {
  anthropic_messages: "Anthropic Messages",
  openai_chat: "OpenAI Chat Completions",
  openai_responses: "OpenAI Responses",
};

export type AgentProfileTest = { ok: boolean; ms: number; reason: string | null };

/** A server group's rule for agent profiles: every profile by name, each saying whether it may work there. */
export type GroupRule = {
  rule: "all" | "listed";
  profiles: { id: string; name: string; model: string | null; allowed: boolean }[];
};

export function readGroupRule(groupId: string): Promise<GroupRule> {
  return apiFetch<GroupRule>(`/server-groups/${groupId}/agent-profiles`);
}

/** Replaces the group's rule; `profile_ids` is empty under `all`. One that changes nothing is refused with 409. */
export function saveGroupRule(groupId: string, rule: GroupRule["rule"], profileIds: string[]): Promise<GroupRule> {
  return apiFetch<GroupRule>(`/server-groups/${groupId}/agent-profiles`, {
    method: "PUT",
    body: { rule, profile_ids: rule === "all" ? [] : profileIds },
  });
}

/** The limits a new profile starts with. */
export const DEFAULT_LIMITS = { timeout_seconds: 600, max_commands: 20, token_budget: 2000000 };

/** Why a profile's Test failed, one sentence for each reason the backend gives. */
export const TEST_REASON_TEXT: Record<string, string> = {
  too_slow: "The model did not answer in time.",
  unreachable: "The provider could not be reached.",
  key_refused: "The provider refused the provider key.",
  unknown_model: "The provider does not know this model.",
  provider_error: "The provider answered with an error.",
  context_too_long: "The request was longer than the model's context allows.",
  vault_unavailable: "The provider key could not be read: the vault was not answering.",
  no_tool_call: "The model answered without calling the test tool: it cannot work as an agent.",
  error: "The model could not be asked.",
};

const NUMBER = new Intl.NumberFormat("en-US");

function part(value: number | null, one: string, many: string, empty: string): string {
  if (value === null) return empty;
  return `${NUMBER.format(value)} ${value === 1 ? one : many}`;
}

/** The three limits of a profile on one line, for example "600 s · 20 commands · 2,000,000 tokens". */
export function limitText(profile: AgentProfile): string {
  const { timeout_seconds, max_commands, token_budget } = profile;
  if (timeout_seconds === null && max_commands === null && token_budget === null) return "none";
  return [
    part(timeout_seconds, "s", "s", "no time limit"),
    part(max_commands, "command", "commands", "no command limit"),
    part(token_budget, "token", "tokens", "no token limit"),
  ].join(" · ");
}

/** The server groups whose rule lets the profile work there. */
export function groupsText(profile: AgentProfile): string {
  if (profile.groups_allowed === 0) return "No group";
  if (profile.groups_allowed === profile.groups_total) return "All groups";
  return `${profile.groups_allowed} of ${profile.groups_total} groups`;
}
