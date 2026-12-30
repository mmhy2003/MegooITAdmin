import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import type { Finding, Proposal, ProposalSummary, SessionHeader, TranscriptRow, WriteUp } from "@/lib/assistant/api";
import { Chat, type EvidenceDraft, MAX_EVIDENCE } from "@/lib/assistant/chat";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

const HEADER: SessionHeader = {
  id: "s1",
  user_id: "u1",
  agent_profile_id: "p1",
  profile_name: "Ops",
  backend: "litellm",
  model: "gpt-x",
  title: null,
  started_at: "2026-12-13T10:00:00Z",
  ended_at: null,
  turn_in_progress: true,
  input_tokens: 0,
  output_tokens: 0,
  cost_microusd: null,
  write_ups: [],
};

function userRow(seq: number, text: string): TranscriptRow {
  return {
    seq,
    role: "user",
    content: { text },
    author_id: "u1",
    tool_call_id: null,
    input_tokens: null,
    output_tokens: null,
    cost_microusd: null,
    created_at: "2026-12-13T10:00:00Z",
  };
}

function agentRow(seq: number, text: string): TranscriptRow {
  return { ...userRow(seq, ""), role: "assistant", author_id: null, content: { text, tool_calls: [] } };
}

const WRITE_UP: WriteUp = {
  id: "w1",
  state: "running",
  reason: null,
  attempt: 1,
  started_at: "2026-12-13T10:20:00Z",
  finished_at: null,
  entry_id: null,
  entry_title: null,
  entry_version: null,
  input_tokens: 0,
  output_tokens: 0,
  cost_microusd: null,
};

const SUMMARY: ProposalSummary = {
  id: "c1",
  tool: "run_command",
  risk_class: "server_read",
  server_group_id: "g1",
  server_group_name: "Web",
  servers: ["web-1"],
  step_count: 1,
  state: "waiting",
  created_at: "2026-12-13T10:00:01Z",
  approvers: [],
  expires_at: "2026-12-13T10:15:01Z",
  reader: {
    may_approve: true,
    may_edit: true,
    may_reject: true,
    blocked_by: null,
    approvals_needed: 1,
    approvals_given: 0,
    code_needed: false,
  },
  session_person: "Ada",
};

const PROPOSAL: Proposal = {
  ...SUMMARY,
  steps: [],
  reason: "Look at the disk",
  expected_effect: null,
  undo: null,
  agent_session_id: "s1",
  own_session: true,
};

const TERMINAL: Omit<EvidenceDraft, "id"> = {
  kind: "terminal",
  serverId: "srv1",
  serverName: "web-1",
  label: "Terminal",
  text: "disk full",
  lines: 1,
  remoteSessionId: "rs1",
  alertId: null,
};
const LOGS: Omit<EvidenceDraft, "id"> = {
  kind: "logs",
  serverId: "srv1",
  serverName: "web-1",
  label: "nginx",
  text: "error 502",
  lines: 1,
  remoteSessionId: null,
  alertId: null,
};
const ALERT: Omit<EvidenceDraft, "id"> = {
  kind: "alert",
  serverId: "srv1",
  serverName: "web-1",
  label: "Alert: Filesystem almost full",
  text: "",
  lines: 0,
  remoteSessionId: null,
  alertId: "al1",
};

function answer(status: number, body: unknown): Promise<Response> {
  const headers = { "content-type": "application/json" };
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers }));
}

function sentBody(call = 0): Record<string, unknown> {
  const [, init] = fetchMock.mock.calls[call] as [string, RequestInit];
  return JSON.parse(init.body as string) as Record<string, unknown>;
}

function sentUrl(call = 0): string {
  return (fetchMock.mock.calls[call] as [string, RequestInit])[0];
}

function latest(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

let chat: Chat | null;

function watching(sessionId = "s1"): Chat {
  chat = new Chat({ sessionId });
  latest().open();
  return chat;
}

beforeEach(() => {
  vi.useFakeTimers();
  installFakeWebSocket();
  vi.stubGlobal("fetch", fetchMock);
  chat = null;
});

afterEach(() => {
  chat?.dispose();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("a new chat", () => {
  it("starts with an empty draft and no socket", () => {
    chat = new Chat({ about: { serverId: "srv1", serverName: "web-1" } });
    const s = chat.snapshot();
    expect(s.sessionId).toBeNull();
    expect(s.socket).toBe("idle");
    expect(s.draft).toEqual({ text: "", evidence: [], about: { serverId: "srv1", serverName: "web-1" } });
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("starts the session on the first send, about its server, and follows it from the last row", async () => {
    chat = new Chat({ about: { serverId: "srv1", serverName: "web-1" } });
    fetchMock.mockImplementation(() =>
      answer(201, { ...HEADER, messages: [userRow(1, "About web-1.\nWhy is the disk full?")] }),
    );
    chat.setText("Why is the disk full?");
    await chat.send({ profileId: "p1" });

    expect(sentUrl()).toBe("/api/agent-sessions");
    expect(sentBody()).toEqual({
      agent_profile_id: "p1",
      message: "About web-1.\nWhy is the disk full?",
      evidence: [],
      allow_secret_like: false,
    });
    const s = chat.snapshot();
    expect(s.sessionId).toBe("s1");
    expect(s.session).toEqual(HEADER);
    expect(s.rows.map((r) => r.seq)).toEqual([1]);
    expect(s.draft).toEqual({ text: "", evidence: [], about: null });
    expect(s.sending).toBe(false);
    latest().open();
    expect(latest().sent).toEqual([{ type: "watch", session_id: "s1", after: 1 }]);
  });

  it("sends a later message to the same session without the about line", async () => {
    chat = new Chat({ about: { serverId: "srv1", serverName: "web-1" } });
    fetchMock.mockImplementationOnce(() => answer(201, { ...HEADER, messages: [userRow(1, "About web-1.\nHi")] }));
    chat.setText("Hi");
    await chat.send({ profileId: "p1" });
    latest().open();
    latest().receive({ type: "rows", rows: [agentRow(2, "Hello")], turn_in_progress: false, totals: {
      input_tokens: 1, output_tokens: 1, cost_microusd: null }, ended_at: null, write_ups: [] });

    fetchMock.mockImplementationOnce(() => answer(200, { ...HEADER, messages: [userRow(3, "And now?")] }));
    chat.setText("And now?");
    await chat.send();
    expect(sentUrl(1)).toBe("/api/agent-sessions/s1/messages");
    expect(sentBody(1)).toEqual({ message: "And now?", evidence: [], allow_secret_like: false });
    expect(chat.snapshot().rows.map((r) => r.seq)).toEqual([1, 2, 3]);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });
});

describe("the secret scan", () => {
  const findings: Finding[] = [{ kind: "assignment", start: 9, end: 23 }];
  const text = "password=hunter2hunter2 and more";

  function refused(): Promise<Response> {
    return answer(422, { detail: { reason: "secret_like", findings } });
  }

  it("keeps the draft and shows the findings on the exact text sent", async () => {
    chat = watching();
    fetchMock.mockImplementation(refused);
    chat.setText(text);
    chat.addEvidence(LOGS);
    await chat.send();
    const s = chat.snapshot();
    expect(s.findings).toEqual({ text, findings });
    expect(s.draft.text).toBe(text);
    expect(s.draft.evidence).toHaveLength(1);
    expect(s.error).toBeNull();
  });

  it("puts the about line in the draft when the first message is refused, so it is not added twice", async () => {
    chat = new Chat({ about: { serverId: "srv1", serverName: "web-1" } });
    fetchMock.mockImplementation(() => answer(422, { detail: { reason: "secret_like", findings: [] } }));
    chat.setText("token");
    await chat.send({ profileId: "p1" });
    const s = chat.snapshot();
    expect(s.findings?.text).toBe("About web-1.\ntoken");
    expect(s.draft).toEqual({ text: "About web-1.\ntoken", evidence: [], about: null });
  });

  it("clears the findings when the text changes, not when it is the same", async () => {
    chat = watching();
    fetchMock.mockImplementation(refused);
    chat.setText(text);
    await chat.send();
    chat.setText(text);
    expect(chat.snapshot().findings).not.toBeNull();
    chat.setText(text + "!");
    expect(chat.snapshot().findings).toBeNull();
  });

  it("puts a vault reference in place of a stored finding and keeps the panel on the new text", async () => {
    chat = watching();
    fetchMock.mockImplementation(refused);
    chat.setText(text);
    await chat.send();
    chat.storeFinding(0, "db-password");
    const s = chat.snapshot();
    expect(s.draft.text).toBe("password=${db-password} and more");
    expect(s.findings).toEqual({ text: "password=${db-password} and more", findings: [] });
  });

  it("takes a removed finding out of the text", async () => {
    chat = watching();
    fetchMock.mockImplementation(refused);
    chat.setText(text);
    await chat.send();
    chat.removeFinding(0);
    expect(chat.snapshot().draft.text).toBe("password= and more");
  });

  it("sends anyway when told the text holds no secret", async () => {
    chat = watching();
    fetchMock.mockImplementation(() => answer(200, { ...HEADER, messages: [userRow(1, text)] }));
    chat.setText(text);
    await chat.send({ allowSecretLike: true });
    expect(sentBody().allow_secret_like).toBe(true);
    expect(chat.snapshot().findings).toBeNull();
  });

  it("shows any other refusal as an error and keeps the draft", async () => {
    chat = watching();
    fetchMock.mockImplementation(() => answer(409, { detail: "turn_in_progress" }));
    chat.setText("Hi");
    await chat.send();
    expect(chat.snapshot().error).toBe("turn_in_progress");
    expect(chat.snapshot().draft.text).toBe("Hi");
  });
});

describe("evidence", () => {
  it("refuses a sixth piece", () => {
    chat = new Chat();
    for (let i = 0; i < MAX_EVIDENCE; i += 1) expect(chat.addEvidence(LOGS)).toBe(true);
    expect(chat.addEvidence(LOGS)).toBe(false);
    expect(chat.snapshot().draft.evidence).toHaveLength(MAX_EVIDENCE);
  });

  it("refuses a second alert", () => {
    chat = new Chat();
    expect(chat.addEvidence(ALERT)).toBe(true);
    expect(chat.addEvidence({ ...ALERT, alertId: "al2" })).toBe(false);
    expect(chat.addEvidence(LOGS)).toBe(true);
    expect(chat.snapshot().draft.evidence.map((e) => e.kind)).toEqual(["alert", "logs"]);
  });

  it("removes a piece by its id", () => {
    chat = new Chat();
    chat.addEvidence(TERMINAL);
    chat.addEvidence(LOGS);
    const [first, second] = chat.snapshot().draft.evidence;
    expect(first.id).not.toBe(second.id);
    chat.removeEvidence(first.id);
    expect(chat.snapshot().draft.evidence).toEqual([second]);
  });

  it("is sent as EvidenceIn", async () => {
    chat = watching();
    fetchMock.mockImplementation(() => answer(200, { ...HEADER, messages: [userRow(1, "Look")] }));
    chat.addEvidence(TERMINAL);
    chat.addEvidence(LOGS);
    chat.addEvidence(ALERT);
    chat.setText("Look");
    await chat.send();
    expect(sentBody().evidence).toEqual([
      { kind: "terminal", remote_session_id: "rs1", text: "disk full" },
      { kind: "logs", server_id: "srv1", label: "nginx", text: "error 502" },
      { kind: "alert", alert_id: "al1" },
    ]);
    expect(chat.snapshot().draft.evidence).toEqual([]);
  });
});

describe("the socket's messages", () => {
  const totals = { input_tokens: 10, output_tokens: 5, cost_microusd: 12300 };

  it("watches an opened session from the start", () => {
    chat = watching();
    expect(chat.snapshot().sessionId).toBe("s1");
    expect(latest().sent).toEqual([{ type: "watch", session_id: "s1", after: 0 }]);
    expect(chat.snapshot().socket).toBe("live");
  });

  it("replaces the state on a session message", () => {
    chat = watching();
    latest().receive({ type: "text", text: "old" });
    latest().receive({
      type: "session",
      session: HEADER,
      rows: [userRow(1, "Hi"), agentRow(2, "Hello")],
      proposals: [SUMMARY, { ...SUMMARY, id: "c2", state: "run" }],
      open: [PROPOSAL],
    });
    const s = chat.snapshot();
    expect(s.session).toEqual(HEADER);
    expect(s.rows.map((r) => r.seq)).toEqual([1, 2]);
    expect(s.proposals).toEqual({ c1: PROPOSAL, c2: { ...SUMMARY, id: "c2", state: "run" } });
    expect(s.partial).toBeNull();
  });

  it("keeps a full proposal over a reconnect's summary of the same state, and not after a change", () => {
    chat = watching();
    const run = { ...PROPOSAL, state: "run" as const };
    latest().receive({ type: "session", session: HEADER, rows: [], proposals: [], open: [] });
    latest().receive({ type: "proposal", proposal: run });
    const summary = { ...SUMMARY, state: "run" as const };
    latest().receive({ type: "session", session: HEADER, rows: [], proposals: [summary], open: [] });
    expect(chat.snapshot().proposals.c1).toEqual(run);
    const rejected = { ...SUMMARY, state: "rejected" as const };
    latest().receive({ type: "session", session: HEADER, rows: [], proposals: [rejected], open: [] });
    expect(chat.snapshot().proposals.c1).toEqual(rejected);
  });

  it("appends rows without duplicates, ends the partial reply and updates the header", () => {
    chat = watching();
    latest().receive({ type: "session", session: HEADER, rows: [userRow(1, "Hi")], proposals: [], open: [] });
    latest().receive({ type: "text", text: "Hel" });
    latest().receive({
      type: "rows",
      rows: [userRow(1, "Hi"), agentRow(2, "Hello")],
      turn_in_progress: false,
      totals,
      ended_at: null,
      write_ups: [],
    });
    const s = chat.snapshot();
    expect(s.rows.map((r) => r.seq)).toEqual([1, 2]);
    expect(s.partial).toBeNull();
    expect(s.session).toEqual({ ...HEADER, turn_in_progress: false, ...totals });
  });

  it("follows from the last row after a reconnect", () => {
    chat = watching();
    latest().receive({ type: "session", session: HEADER, rows: [userRow(1, "Hi")], proposals: [], open: [] });
    latest().receive({
      type: "rows",
      rows: [agentRow(2, "Hello")],
      turn_in_progress: false,
      totals,
      ended_at: null,
      write_ups: [],
    });
    latest().drop(1011);
    expect(chat.snapshot().socket).toBe("reconnecting");
    vi.advanceTimersByTime(1000);
    latest().open();
    expect(latest().sent).toEqual([{ type: "watch", session_id: "s1", after: 2 }]);
    latest().receive({ type: "session", session: HEADER, rows: [], proposals: [], open: [] });
    expect(chat.snapshot().rows.map((r) => r.seq)).toEqual([1, 2]);
  });

  it("appends text to the partial reply, on time after a rows message", () => {
    chat = watching();
    latest().receive({
      type: "rows",
      rows: [userRow(1, "Hi")],
      turn_in_progress: true,
      totals,
      ended_at: null,
      write_ups: [],
    });
    latest().receive({ type: "text", text: "Hel" });
    latest().receive({ type: "text", text: "lo" });
    expect(chat.snapshot().partial).toEqual({ text: "Hello", late: false });
  });

  it("updates the write-ups on a rows message without rows, and keeps the rows", () => {
    chat = watching();
    const session = { ...HEADER, turn_in_progress: false };
    latest().receive({ type: "session", session, rows: [userRow(1, "Hi")], proposals: [], open: [] });
    latest().receive({
      type: "rows",
      rows: [],
      turn_in_progress: false,
      totals,
      ended_at: null,
      write_ups: [WRITE_UP],
    });
    const s = chat.snapshot();
    expect(s.session).toEqual({ ...session, ...totals, write_ups: [WRITE_UP] });
    expect(s.rows.map((r) => r.seq)).toEqual([1]);
  });

  it("keeps the partial reply, and that it is late, when only the write-ups changed", () => {
    chat = watching();
    const writeUps = { type: "rows", rows: [], turn_in_progress: true, totals, ended_at: null, write_ups: [WRITE_UP] };
    latest().receive({ type: "session", session: HEADER, rows: [userRow(1, "Hi")], proposals: [], open: [] });
    latest().receive(writeUps);
    latest().receive({ type: "text", text: "lo" });
    expect(chat.snapshot().partial).toEqual({ text: "lo", late: true });
    latest().receive({ ...writeUps, write_ups: [{ ...WRITE_UP, state: "stopped" }] });
    expect(chat.snapshot().partial).toEqual({ text: "lo", late: true });
  });

  it("ends the partial reply when the turn changed, without a row", () => {
    chat = watching();
    latest().receive({ type: "session", session: HEADER, rows: [userRow(1, "Hi")], proposals: [], open: [] });
    latest().receive({ type: "text", text: "lo" });
    latest().receive({ type: "rows", rows: [], turn_in_progress: false, totals, ended_at: null, write_ups: [] });
    expect(chat.snapshot().partial).toBeNull();
  });

  it("marks the text late after a session message with a turn in progress", () => {
    chat = watching();
    latest().receive({ type: "session", session: HEADER, rows: [], proposals: [], open: [] });
    latest().receive({ type: "text", text: "lo" });
    expect(chat.snapshot().partial).toEqual({ text: "lo", late: true });
  });

  it("is not late after a session message without a turn in progress", () => {
    chat = watching();
    latest().receive({
      type: "session",
      session: { ...HEADER, turn_in_progress: false },
      rows: [],
      proposals: [],
      open: [],
    });
    latest().receive({ type: "text", text: "Hi" });
    expect(chat.snapshot().partial).toEqual({ text: "Hi", late: false });
  });

  it("replaces a proposal", () => {
    chat = watching();
    latest().receive({ type: "session", session: HEADER, rows: [], proposals: [SUMMARY], open: [] });
    const run = { ...PROPOSAL, state: "run" as const };
    latest().receive({ type: "proposal", proposal: run });
    expect(chat.snapshot().proposals).toEqual({ c1: run });
  });

  it("is refused when the session is not the reader's", () => {
    chat = watching();
    latest().receive({ type: "refused", reason: "not_found" });
    expect(chat.snapshot().refused).toBe(true);
  });

  it("ignores a session message of a session it no longer watches", () => {
    chat = watching();
    chat.open("s2");
    latest().receive({ type: "session", session: HEADER, rows: [userRow(1, "Hi")], proposals: [], open: [] });
    expect(chat.snapshot().session).toBeNull();
    expect(chat.snapshot().rows).toEqual([]);
    expect(latest().sent).toEqual([
      { type: "watch", session_id: "s1", after: 0 },
      { type: "watch", session_id: "s2", after: 0 },
    ]);
  });
});

describe("decisions", () => {
  it("puts the answered proposal in place on an approval", async () => {
    chat = watching();
    latest().receive({ type: "session", session: HEADER, rows: [], proposals: [SUMMARY], open: [] });
    const approved = { ...PROPOSAL, state: "approved" as const };
    fetchMock.mockImplementation(() => answer(200, approved));
    expect(await chat.approve("c1", null)).toBeNull();
    expect(sentUrl()).toBe("/api/proposals/c1/approve");
    expect(chat.snapshot().proposals.c1).toEqual(approved);
  });

  it("answers the error of a refused approval and leaves the proposal", async () => {
    chat = watching();
    latest().receive({ type: "session", session: HEADER, rows: [], proposals: [SUMMARY], open: [] });
    fetchMock.mockImplementation(() => answer(403, { detail: "code_invalid" }));
    const error = await chat.approve("c1", "123456");
    expect(error).toMatchObject({ status: 403, detail: "code_invalid" });
    expect(chat.snapshot().proposals.c1).toEqual(SUMMARY);
  });

  it("edits a command and rejects with a reason", async () => {
    chat = watching();
    const edited = { ...PROPOSAL, approvers: [] };
    fetchMock.mockImplementationOnce(() => answer(200, edited));
    expect(await chat.editCommand("c1", 1, "df -h /")).toBeNull();
    expect(sentUrl()).toBe("/api/proposals/c1/steps/1/command");
    expect(chat.snapshot().proposals.c1).toEqual(edited);

    const rejected = { ...PROPOSAL, state: "rejected" as const };
    fetchMock.mockImplementationOnce(() => answer(200, rejected));
    expect(await chat.reject("c1", "Wrong server")).toBeNull();
    expect(sentBody(1)).toEqual({ reason: "Wrong server" });
    expect(chat.snapshot().proposals.c1).toEqual(rejected);
  });
});

describe("stop and end", () => {
  it("stops the turn and ends the session with their answers", async () => {
    chat = watching();
    fetchMock.mockImplementationOnce(() =>
      answer(200, { ...HEADER, turn_in_progress: false, messages: [agentRow(3, "Stopped")] }),
    );
    await chat.stop();
    expect(sentUrl()).toBe("/api/agent-sessions/s1/stop");
    expect(chat.snapshot().session?.turn_in_progress).toBe(false);
    expect(chat.snapshot().rows.map((r) => r.seq)).toEqual([3]);

    fetchMock.mockImplementationOnce(() => answer(409, { detail: "turn_in_progress" }));
    await chat.end();
    expect(sentUrl(1)).toBe("/api/agent-sessions/s1/end");
    expect(chat.snapshot().error).toBe("turn_in_progress");
  });
});

describe("the snapshot", () => {
  it("is the same object until something changes, and tells subscribers", () => {
    const onChange = vi.fn();
    chat = new Chat({ onChange });
    const listener = vi.fn();
    const unsubscribe = chat.subscribe(listener);
    const first = chat.snapshot();
    expect(chat.snapshot()).toBe(first);
    chat.setText("Hi");
    expect(chat.snapshot()).not.toBe(first);
    expect(chat.snapshot().draft.text).toBe("Hi");
    expect(listener).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledTimes(1);
    unsubscribe();
    chat.clearAbout();
    expect(listener).toHaveBeenCalledTimes(1);
  });
});

describe("dispose", () => {
  it("closes the socket", () => {
    chat = watching();
    const ws = latest();
    chat.dispose();
    chat = null;
    expect(ws.closedByClient).toBe(true);
    vi.advanceTimersByTime(30_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });
});
