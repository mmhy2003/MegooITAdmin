import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import type { SessionHeader, WriteUp } from "@/lib/assistant/api";
import {
  AgentSessionSocket,
  type AgentSocketStatus,
  agentSocketUrl,
  type SessionMessage,
} from "@/lib/assistant/socket";
import { goTo } from "@/lib/auth/navigate";
import { BACKOFF_MS } from "@/lib/live-socket";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

let statuses: AgentSocketStatus[];
let messages: SessionMessage[];
let socket: AgentSessionSocket | null;

function start(): AgentSessionSocket {
  socket = new AgentSessionSocket({ onMessage: (m) => messages.push(m), onStatus: (s) => statuses.push(s) });
  return socket;
}

function latest(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

beforeEach(() => {
  vi.useFakeTimers();
  installFakeWebSocket();
  statuses = [];
  messages = [];
  socket = null;
  window.history.pushState({}, "", "/assistant?session=s1");
});

afterEach(() => {
  socket?.close();
  vi.mocked(goTo).mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("agentSocketUrl", () => {
  it("uses wss under https and ws otherwise", () => {
    expect(agentSocketUrl({ protocol: "https:", host: "a.example" })).toBe("wss://a.example/api/ws/agent-session");
    expect(agentSocketUrl({ protocol: "http:", host: "localhost:3000" })).toBe(
      "ws://localhost:3000/api/ws/agent-session",
    );
  });
});

describe("AgentSessionSocket", () => {
  it("connects on the first watch and sends it once open", () => {
    const s = start();
    expect(FakeWebSocket.instances).toHaveLength(0);
    s.watch("s1", 4);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(latest().url).toBe(`ws://${window.location.host}/api/ws/agent-session`);
    expect(latest().sent).toEqual([]);
    expect(statuses).toEqual(["connecting"]);
    latest().open();
    expect(statuses).toEqual(["connecting", "live"]);
    expect(latest().sent).toEqual([{ type: "watch", session_id: "s1", after: 4 }]);
  });

  it("sends a later watch at once on the same connection", () => {
    const s = start();
    s.watch("s1", 0);
    latest().open();
    s.watch("s2", 0);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(latest().sent).toEqual([
      { type: "watch", session_id: "s1", after: 0 },
      { type: "watch", session_id: "s2", after: 0 },
    ]);
  });

  it("passes the messages on and skips a frame that is not JSON", () => {
    const s = start();
    s.watch("s1", 0);
    latest().open();
    latest().receive("not json");
    latest().receive({ type: "text", text: "Checking" });
    expect(messages).toEqual([{ type: "text", text: "Checking" }]);
  });

  it("brings the write-ups in the session and in its changes", () => {
    const writeUp: WriteUp = {
      id: "w1",
      state: "done",
      reason: null,
      attempt: 1,
      started_at: "2026-12-13T10:20:00Z",
      finished_at: "2026-12-13T10:21:00Z",
      entry_id: "e1",
      entry_title: "Disk full on web-1",
      entry_version: 1,
      input_tokens: 900,
      output_tokens: 120,
      cost_microusd: 4200,
    };
    const totals = { input_tokens: 900, output_tokens: 120, cost_microusd: 4200 };
    const session: SessionHeader = {
      id: "s1",
      user_id: "u1",
      agent_profile_id: "p1",
      profile_name: "Ops",
      backend: "litellm",
      model: "gpt-x",
      title: null,
      started_at: "2026-12-13T10:00:00Z",
      ended_at: null,
      turn_in_progress: false,
      ...totals,
      write_ups: [writeUp],
    };
    const sent: SessionMessage[] = [
      { type: "session", session, rows: [], proposals: [], open: [] },
      { type: "rows", rows: [], turn_in_progress: false, totals, ended_at: null, write_ups: [writeUp] },
    ];
    start().watch("s1", 0);
    latest().open();
    for (const message of sent) latest().receive(message);
    const held = messages.map((m) => {
      if (m.type === "session") return m.session.write_ups;
      return m.type === "rows" ? m.write_ups : null;
    });
    expect(held).toEqual([[writeUp], [writeUp]]);
  });

  it("reconnects after a close and watches from the latest seq", () => {
    const s = start();
    s.watch("s1", 0);
    latest().open();
    s.setAfter(9);
    latest().drop(1011);
    expect(statuses).toEqual(["connecting", "live", "reconnecting"]);
    vi.advanceTimersByTime(BACKOFF_MS[0] - 1);
    expect(FakeWebSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(2);
    latest().open();
    expect(latest().sent).toEqual([{ type: "watch", session_id: "s1", after: 9 }]);
    expect(statuses).toEqual(["connecting", "live", "reconnecting", "live"]);
  });

  it("waits longer after each failed reconnect", () => {
    const s = start();
    s.watch("s1", 0);
    latest().drop(1006);
    vi.advanceTimersByTime(BACKOFF_MS[0]);
    latest().drop(1006);
    vi.advanceTimersByTime(BACKOFF_MS[1] - 1);
    expect(FakeWebSocket.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it("sends a signed-out person to sign-in on 4401 and does not reconnect", () => {
    const s = start();
    s.watch("s1", 0);
    latest().open();
    latest().drop(4401);
    expect(goTo).toHaveBeenCalledWith("/login?next=" + encodeURIComponent("/assistant?session=s1"));
    expect(statuses[statuses.length - 1]).toBe("closed");
    vi.advanceTimersByTime(BACKOFF_MS[BACKOFF_MS.length - 1]);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("stops reconnecting once closed", () => {
    const s = start();
    s.watch("s1", 0);
    latest().open();
    latest().drop(1011);
    s.close();
    vi.advanceTimersByTime(BACKOFF_MS[BACKOFF_MS.length - 1]);
    expect(FakeWebSocket.instances).toHaveLength(1);
    s.watch("s2", 0);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("closes the open connection on close", () => {
    const s = start();
    s.watch("s1", 0);
    latest().open();
    s.close();
    expect(latest().closedByClient).toBe(true);
    vi.advanceTimersByTime(BACKOFF_MS[BACKOFF_MS.length - 1]);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });
});
