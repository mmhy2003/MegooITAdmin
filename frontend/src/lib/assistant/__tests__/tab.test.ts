import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import type { ProposalSummary, SessionHeader } from "@/lib/assistant/api";
import { ChatTab } from "@/lib/assistant/tab";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const LOCATION = { protocol: "http:", host: "localhost:3000" };
const ABOUT = { serverId: "srv1", serverName: "web-1" };

const HEADER: SessionHeader = {
  id: "s1",
  user_id: "u1",
  agent_profile_id: "p1",
  profile_name: "Ops",
  backend: "litellm",
  model: "gpt-x",
  title: "Disk on web-1",
  started_at: "2026-12-13T10:00:00Z",
  ended_at: null,
  turn_in_progress: false,
  input_tokens: 0,
  output_tokens: 0,
  cost_microusd: null,
  write_ups: [],
};

const WAITING: ProposalSummary = {
  id: "pr1",
  tool: "run_command",
  risk_class: "change",
  server_group_id: "g1",
  server_group_name: "Web",
  servers: ["web-1"],
  step_count: 1,
  state: "waiting",
  created_at: "2026-12-13T10:01:00Z",
  approvers: [],
  reader: {
    may_approve: true,
    may_edit: true,
    may_reject: true,
    blocked_by: null,
    approvals_needed: 1,
    approvals_given: 0,
    code_needed: false,
  },
  expires_at: "2026-12-13T10:16:00Z",
  session_person: "Ada",
};

let tabs: ChatTab[] = [];

function make(target: { sessionId?: string; about?: typeof ABOUT }, onChange: () => void = () => {}): ChatTab {
  const tab = new ChatTab("t1", target, { onChange, location: LOCATION });
  tabs.push(tab);
  return tab;
}

function latest(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

/** The socket shows session s1 with `header` and `proposals`. */
function show(header: Partial<SessionHeader> = {}, proposals: ProposalSummary[] = []) {
  latest().receive({ type: "session", session: { ...HEADER, ...header }, rows: [], proposals, open: [] });
}

beforeEach(() => {
  installFakeWebSocket();
});

afterEach(() => {
  for (const tab of tabs) tab.dispose();
  tabs = [];
  vi.unstubAllGlobals();
});

describe("ChatTab", () => {
  it("a new chat about a server is titled after it", () => {
    const tab = make({ about: ABOUT });
    expect(tab.snapshot()).toEqual({
      kind: "chat",
      id: "t1",
      sessionId: null,
      title: "About web-1",
      state: "new",
      about: ABOUT,
    });
    expect(tab.chat.snapshot().draft.about).toEqual(ABOUT);
  });

  it("a new chat without a server is a New chat", () => {
    expect(make({}).snapshot()).toMatchObject({ title: "New chat", state: "new", about: null });
  });

  it("a tab on a session watches it and takes its title and state", () => {
    const tab = make({ sessionId: "s1" });
    latest().open();
    expect(latest().sent).toEqual([{ type: "watch", session_id: "s1", after: 0 }]);
    show();
    expect(tab.snapshot()).toMatchObject({ sessionId: "s1", title: "Disk on web-1", state: "idle" });
  });

  it("the state follows the turn, a waiting proposal and the end", () => {
    const tab = make({ sessionId: "s1" });
    latest().open();
    show({ turn_in_progress: true });
    expect(tab.snapshot().state).toBe("working");
    show({}, [WAITING]);
    expect(tab.snapshot().state).toBe("waiting_approval");
    show({ ended_at: "2026-12-13T11:00:00Z" }, [WAITING]);
    expect(tab.snapshot().state).toBe("ended");
  });

  it("the snapshot changes, and onChange is called, only when the face changes", () => {
    const onChange = vi.fn();
    const tab = make({ sessionId: "s1" }, onChange);
    latest().open();
    show();
    const before = tab.snapshot();
    const calls = onChange.mock.calls.length;
    latest().receive({ type: "text", text: "Looking" });
    tab.chat.setText("hello");
    expect(tab.snapshot()).toBe(before);
    expect(onChange).toHaveBeenCalledTimes(calls);
    show({ turn_in_progress: true });
    expect(tab.snapshot()).not.toBe(before);
    expect(onChange).toHaveBeenCalledTimes(calls + 1);
  });

  it("dispose disposes the chat", () => {
    const tab = make({ sessionId: "s1" });
    const ws = latest();
    ws.open();
    tab.dispose();
    expect(ws.closedByClient).toBe(true);
  });
});
