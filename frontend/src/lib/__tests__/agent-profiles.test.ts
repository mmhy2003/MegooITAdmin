import { describe, expect, it } from "vitest";
import { type AgentProfile, DEFAULT_LIMITS, groupsText, limitText } from "@/lib/agent-profiles";

const PROFILE: AgentProfile = {
  id: "p1",
  name: "Triage",
  backend: "litellm",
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
