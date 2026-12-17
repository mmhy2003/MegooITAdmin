import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  API_FAMILY_TEXT,
  type AgentProfile,
  DEFAULT_LIMITS,
  groupsText,
  limitText,
  readAcpAgents,
} from "@/lib/agent-profiles";
import { apiFetch } from "@/lib/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));

const PROFILE: AgentProfile = {
  id: "p1",
  name: "Triage",
  backend: "litellm",
  agent: null,
  model: "openrouter/anthropic/claude-sonnet-4.5",
  api_base: null,
  key_set: true,
  key_changed_at: "2026-12-01T10:00:00Z",
  system_instructions: null,
  ...DEFAULT_LIMITS,
  groups_allowed: 5,
  groups_total: 5,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
};

describe("limitText", () => {
  it("reads the three limits with their units and thousands separators", () => {
    expect(limitText(PROFILE)).toBe("600 s · 20 commands · 2,000,000 tokens");
  });

  it("says which limit is empty", () => {
    expect(limitText({ ...PROFILE, timeout_seconds: null, max_commands: 1 })).toBe(
      "no time limit · 1 command · 2,000,000 tokens",
    );
    expect(limitText({ ...PROFILE, max_commands: null, token_budget: null })).toBe(
      "600 s · no command limit · no token limit",
    );
  });

  it("says none when every limit is empty", () => {
    expect(limitText({ ...PROFILE, timeout_seconds: null, max_commands: null, token_budget: null })).toBe("none");
  });
});

describe("groupsText", () => {
  it.each([
    [5, 5, "All groups"],
    [3, 5, "3 of 5 groups"],
    [1, 5, "1 of 5 groups"],
    [0, 5, "No group"],
    [0, 0, "No group"],
  ])("reads %i allowed of %i as %s", (allowed, total, text) => {
    expect(groupsText({ ...PROFILE, groups_allowed: allowed, groups_total: total })).toBe(text);
  });
});

describe("readAcpAgents", () => {
  beforeEach(() => vi.mocked(apiFetch).mockReset());

  it("reads the ACP agents a profile may run and whether sandboxes are on", async () => {
    const answer = { sandboxes: true, agents: [] };
    vi.mocked(apiFetch).mockResolvedValue(answer);

    await expect(readAcpAgents()).resolves.toBe(answer);
    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles/agents");
  });
});

describe("API_FAMILY_TEXT", () => {
  it("names each API family the relay counts", () => {
    expect(API_FAMILY_TEXT).toEqual({
      anthropic_messages: "Anthropic Messages",
      openai_chat: "OpenAI Chat Completions",
      openai_responses: "OpenAI Responses",
    });
  });
});
