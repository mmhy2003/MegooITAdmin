import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import {
  approveProposal,
  editCommand,
  endSession,
  forbiddenRuleOf,
  listProfiles,
  listProposals,
  listSessions,
  readProposal,
  readSession,
  rejectProposal,
  reportViewed,
  secretLikeOf,
  sendMessage,
  startSession,
  stopTurn,
} from "@/lib/assistant/api";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockImplementation(() =>
    Promise.resolve(new Response(JSON.stringify({}), { status: 200, headers: { "content-type": "application/json" } })),
  );
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

function sent(): { url: string; method: string; body: unknown } {
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
  const json = init.body === undefined ? undefined : JSON.parse(init.body as string);
  return { url, method: init.method ?? "", body: json };
}

const body = { message: "Why is nginx down?", evidence: [], allow_secret_like: false };

describe("the agent session calls", () => {
  it("lists the person's sessions, from a point when given", async () => {
    await listSessions();
    expect(sent()).toEqual({ url: "/api/agent-sessions", method: "GET", body: undefined });

    fetchMock.mockClear();
    await listSessions("2026-12-01T10:00:00+00:00");
    expect(sent().url).toBe("/api/agent-sessions?before=2026-12-01T10%3A00%3A00%2B00%3A00");
  });

  it("reads a session after a row", async () => {
    await readSession("s1");
    expect(sent()).toEqual({ url: "/api/agent-sessions/s1?after=0", method: "GET", body: undefined });

    fetchMock.mockClear();
    await readSession("s1", 7);
    expect(sent().url).toBe("/api/agent-sessions/s1?after=7");
  });

  it("lists the profiles a person may pick", async () => {
    await listProfiles();
    expect(sent()).toEqual({ url: "/api/agent-sessions/profiles", method: "GET", body: undefined });
  });

  it("starts a session with the profile, the message, the evidence and the override", async () => {
    const evidence = [{ kind: "logs" as const, server_id: "srv", label: "nginx", text: "error" }];
    await startSession("p1", { message: "Look", evidence, allow_secret_like: true });
    expect(sent()).toEqual({
      url: "/api/agent-sessions",
      method: "POST",
      body: { agent_profile_id: "p1", message: "Look", evidence, allow_secret_like: true },
    });
  });

  it("sends a message", async () => {
    await sendMessage("s1", body);
    expect(sent()).toEqual({ url: "/api/agent-sessions/s1/messages", method: "POST", body });
  });

  it("stops a turn and ends a session", async () => {
    await stopTurn("s1");
    expect(sent()).toEqual({ url: "/api/agent-sessions/s1/stop", method: "POST", body: undefined });

    fetchMock.mockClear();
    await endSession("s1");
    expect(sent()).toEqual({ url: "/api/agent-sessions/s1/end", method: "POST", body: undefined });
  });
});

describe("the proposal calls", () => {
  it("lists proposals with only the filters given", async () => {
    await listProposals({ waiting: true, server_group_id: "g", before: "t" });
    expect(sent()).toEqual({
      url: "/api/proposals?waiting=true&server_group_id=g&before=t",
      method: "GET",
      body: undefined,
    });

    fetchMock.mockClear();
    await listProposals({ waiting: false, state: "run", limit: 20 });
    expect(sent().url).toBe("/api/proposals?waiting=false&state=run&limit=20");

    fetchMock.mockClear();
    await listProposals({});
    expect(sent().url).toBe("/api/proposals");
  });

  it("reports a view and resolves on 204", async () => {
    fetchMock.mockImplementationOnce(() => Promise.resolve(new Response(null, { status: 204 })));
    await expect(reportViewed("p")).resolves.toBeUndefined();
    expect(sent()).toEqual({ url: "/api/proposals/p/viewed", method: "POST", body: undefined });
  });

  it("reads a proposal", async () => {
    await readProposal("p1");
    expect(sent()).toEqual({ url: "/api/proposals/p1", method: "GET", body: undefined });
  });

  it("approves without a code, or with one", async () => {
    await approveProposal("p1", null);
    expect(sent()).toEqual({ url: "/api/proposals/p1/approve", method: "POST", body: {} });

    fetchMock.mockClear();
    await approveProposal("p1", "123456");
    expect(sent()).toEqual({ url: "/api/proposals/p1/approve", method: "POST", body: { code: "123456" } });
  });

  it("edits a step's command", async () => {
    await editCommand("p1", 2, "systemctl restart nginx");
    expect(sent()).toEqual({
      url: "/api/proposals/p1/steps/2/command",
      method: "POST",
      body: { command: "systemctl restart nginx" },
    });
  });

  it("rejects with a reason", async () => {
    await rejectProposal("p1", "Not on a Friday");
    expect(sent()).toEqual({ url: "/api/proposals/p1/reject", method: "POST", body: { reason: "Not on a Friday" } });
  });
});

describe("the refusal readers", () => {
  const findings = [{ kind: "token", start: 4, end: 44 }];

  it("reads the findings of a secret-like refusal", () => {
    const error = new ApiError(422, "invalid", { detail: { reason: "secret_like", findings } });
    expect(secretLikeOf(error)).toEqual(findings);
  });

  it("answers null for any other error", () => {
    expect(secretLikeOf(new ApiError(422, "too_large", { detail: "too_large" }))).toBeNull();
    expect(secretLikeOf(new ApiError(409, "invalid", { detail: { reason: "secret_like", findings } }))).toBeNull();
    expect(secretLikeOf(new ApiError(422, "invalid", { detail: { reason: "forbidden", rule: "rm_root" } }))).toBeNull();
    expect(secretLikeOf(new Error("boom"))).toBeNull();
  });

  it("reads the rule of a forbidden command", () => {
    const error = new ApiError(422, "invalid", { detail: { reason: "forbidden", rule: "rm_root" } });
    expect(forbiddenRuleOf(error)).toBe("rm_root");
    expect(forbiddenRuleOf(new ApiError(422, "invalid", { detail: { reason: "secret_like", findings } }))).toBeNull();
    expect(forbiddenRuleOf(new ApiError(409, "already_decided", { detail: "already_decided" }))).toBeNull();
    expect(forbiddenRuleOf(null)).toBeNull();
  });
});
