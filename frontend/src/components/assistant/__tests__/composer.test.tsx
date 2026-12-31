import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useSyncExternalStore } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { Composer } from "@/components/assistant/composer";
import type { PickableProfile, SessionHeader, TranscriptRow } from "@/lib/assistant/api";
import { Chat } from "@/lib/assistant/chat";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

const PROFILES: PickableProfile[] = [
  { id: "p1", name: "Ops", model: "gpt-x" },
  { id: "p2", name: "Security", model: null },
];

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
  turn_in_progress: false,
  input_tokens: 0,
  output_tokens: 0,
  cost_microusd: null,
  write_ups: [],
};

const ROW: TranscriptRow = {
  seq: 1,
  role: "user",
  content: { text: "Hi" },
  author_id: "u1",
  tool_call_id: null,
  input_tokens: null,
  output_tokens: null,
  cost_microusd: null,
  created_at: "2026-12-13T10:00:00Z",
};

function answer(status: number, body: unknown): Promise<Response> {
  const headers = { "content-type": "application/json" };
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers }));
}

function sent(call = 0): { url: string; body: Record<string, unknown> } {
  const [url, init] = fetchMock.mock.calls[call] as [string, RequestInit];
  return { url, body: init.body ? (JSON.parse(init.body as string) as Record<string, unknown>) : {} };
}

function latest(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

let chat: Chat | null = null;

function Harness({ onNewChat, profiles = PROFILES }: { onNewChat?: () => void; profiles?: PickableProfile[] }) {
  const current = chat as Chat;
  const snapshot = useSyncExternalStore(
    (listener) => current.subscribe(listener),
    () => current.snapshot(),
  );
  return (
    <Composer
      chat={current}
      snapshot={snapshot}
      profiles={profiles}
      canStore
      dialog={{ groups: [{ id: "g1", name: "Web" }], platform: false, servers: [] }}
      onNewChat={onNewChat}
    />
  );
}

function renderComposer(options: ConstructorParameters<typeof Chat>[0] = {}) {
  chat = new Chat(options);
  const onNewChat = vi.fn();
  render(<Harness onNewChat={onNewChat} />);
  return { chat, onNewChat, user: userEvent.setup() };
}

/** A chat on session s1, which the socket has shown with `header`. */
function renderOnSession(header: Partial<SessionHeader> = {}) {
  const rendered = renderComposer({ sessionId: "s1" });
  act(() => {
    latest().open();
    latest().receive({ type: "session", session: { ...HEADER, ...header }, rows: [ROW], proposals: [], open: [] });
  });
  return rendered;
}

beforeEach(() => {
  installFakeWebSocket();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  chat?.dispose();
  chat = null;
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("Composer", () => {
  it("picks the agent profile of a new chat", async () => {
    fetchMock.mockImplementation(() => answer(201, { ...HEADER, id: "s9", messages: [] }));
    const { user } = renderComposer();

    const picker = screen.getByRole("combobox", { name: "Agent profile" });
    expect(picker).toHaveTextContent("Ops");
    await user.click(picker);
    await user.click(await screen.findByRole("option", { name: "Security" }));
    await user.type(screen.getByRole("textbox", { name: "Message" }), "Hello");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(sent().url).toBe("/api/agent-sessions");
    expect(sent().body).toEqual(expect.objectContaining({ agent_profile_id: "p2", message: "Hello" }));
  });

  it("picks the first profile when the profiles arrive after the composer", async () => {
    fetchMock.mockImplementation(() => answer(201, { ...HEADER, messages: [] }));
    chat = new Chat();
    const { rerender } = render(<Harness onNewChat={vi.fn()} profiles={[]} />);
    rerender(<Harness onNewChat={vi.fn()} profiles={PROFILES} />);
    const user = userEvent.setup();

    expect(screen.getByRole("combobox", { name: "Agent profile" })).toHaveTextContent("Ops");
    await user.type(screen.getByRole("textbox", { name: "Message" }), "Hello");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(sent().body).toEqual(expect.objectContaining({ agent_profile_id: "p1" }));
  });

  it("has no profile picker once the chat has a session", () => {
    renderOnSession();
    expect(screen.queryByRole("combobox", { name: "Agent profile" })).not.toBeInTheDocument();
  });

  it("shows the About chip and removes it", async () => {
    const { user, chat } = renderComposer({ about: { serverId: "srv1", serverName: "web-1" } });

    expect(screen.getByText("About web-1")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove About web-1" }));

    expect(screen.queryByText("About web-1")).not.toBeInTheDocument();
    expect(chat.snapshot().draft.about).toBeNull();
  });

  it("shows the evidence chips with their lines and removes one", async () => {
    const { user, chat } = renderComposer();
    act(() => {
      chat.addEvidence({
        kind: "terminal", serverId: "srv1", serverName: "web-1", label: "Terminal selection", text: "a\nb\nc",
        lines: 3, remoteSessionId: "rs1", alertId: null,
      });
      chat.addEvidence({
        kind: "logs", serverId: "srv2", serverName: "db-1", label: "nginx.service", text: "error", lines: 1,
        remoteSessionId: null, alertId: null,
      });
    });

    const chips = screen.getAllByTestId("evidence-chip");
    expect(chips).toHaveLength(2);
    expect(chips[0]).toHaveTextContent("Terminal selection");
    expect(chips[0]).toHaveTextContent("web-1");
    expect(chips[0]).toHaveTextContent("3 lines");
    expect(chips[1]).toHaveTextContent("1 line");

    await user.click(screen.getByRole("button", { name: "Remove Terminal selection" }));

    expect(screen.getAllByTestId("evidence-chip")).toHaveLength(1);
    expect(chat.snapshot().draft.evidence.map((e) => e.label)).toEqual(["nginx.service"]);
  });

  it("shows an alert chip as the alert, with no line count", () => {
    const { chat } = renderComposer();
    act(() => {
      chat.addEvidence({
        kind: "alert", serverId: "srv1", serverName: "web-1", label: "Alert: Filesystem almost full", text: "",
        lines: 0, remoteSessionId: null, alertId: "al1",
      });
    });

    const [chip] = screen.getAllByTestId("evidence-chip");
    expect(chip).toHaveTextContent("Alert: Filesystem almost full");
    expect(chip).toHaveTextContent("web-1");
    expect(chip).not.toHaveTextContent("line");
    expect(chip.querySelector("svg.lucide-bell")).not.toBeNull();
  });

  it("disables Send while the text is empty and while sending", async () => {
    let finish: (r: Response) => void = () => undefined;
    fetchMock.mockImplementation(() => new Promise<Response>((resolve) => (finish = resolve)));
    const { user } = renderOnSession();

    const send = screen.getByRole("button", { name: "Send" });
    expect(send).toBeDisabled();
    await user.type(screen.getByRole("textbox", { name: "Message" }), "   ");
    expect(send).toBeDisabled();
    await user.type(screen.getByRole("textbox", { name: "Message" }), "Why?");
    expect(send).toBeEnabled();

    await user.click(send);
    expect(sent().url).toBe("/api/agent-sessions/s1/messages");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();

    await act(async () => {
      finish(new Response(JSON.stringify({ ...HEADER, messages: [ROW] }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }));
    });
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("");
  });

  it("shows Stop instead of Send while a turn is in progress", async () => {
    fetchMock.mockImplementation(() => answer(200, { ...HEADER, messages: [ROW] }));
    const { user } = renderOnSession({ turn_in_progress: true });

    expect(screen.queryByRole("button", { name: "Send" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Stop" }));

    expect(sent().url).toBe("/api/agent-sessions/s1/stop");
  });

  it("shows the findings of a refused message and hides them once the person types", async () => {
    fetchMock.mockImplementation(() =>
      answer(422, { detail: { reason: "secret_like", findings: [{ kind: "assignment", start: 0, end: 23 }] } }),
    );
    const { user } = renderOnSession();
    const box = screen.getByRole("textbox", { name: "Message" });

    await user.click(box);
    await user.paste("password=hunter2hunter2");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByRole("region", { name: "Secret-like text" })).toBeInTheDocument();
    expect(screen.getByText("Password or key assignment")).toBeInTheDocument();

    await user.type(box, "!");

    expect(screen.queryByRole("region", { name: "Secret-like text" })).not.toBeInTheDocument();
  });

  it("sends anyway with the override from the findings panel", async () => {
    fetchMock.mockImplementationOnce(() =>
      answer(422, { detail: { reason: "secret_like", findings: [{ kind: "assignment", start: 0, end: 23 }] } }),
    );
    fetchMock.mockImplementationOnce(() => answer(201, { ...HEADER, messages: [] }));
    const { user } = renderComposer();

    await user.click(screen.getByRole("textbox", { name: "Message" }));
    await user.paste("password=hunter2hunter2");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(await screen.findByRole("button", { name: "Send anyway, these are not secrets" }));

    expect(sent(1).url).toBe("/api/agent-sessions");
    expect(sent(1).body).toEqual(
      expect.objectContaining({ agent_profile_id: "p1", message: "password=hunter2hunter2", allow_secret_like: true }),
    );
  });

  it("puts the stored secret's name in place of the finding", async () => {
    fetchMock.mockImplementationOnce(() =>
      answer(422, { detail: { reason: "secret_like", findings: [{ kind: "assignment", start: 9, end: 23 }] } }),
    );
    fetchMock.mockImplementationOnce(() =>
      answer(201, { id: "sec-1", name: "db-password", type: "password", group_id: "g1" }),
    );
    const { user } = renderOnSession();
    const box = screen.getByRole("textbox", { name: "Message" });

    await user.click(box);
    await user.paste("password=hunter2hunter2");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(await screen.findByRole("button", { name: "Store in vault" }));
    await user.click(screen.getByRole("textbox", { name: "Name" }));
    await user.paste("db-password");
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(box).toHaveValue("password=${db-password}");
    // Only the refused send and the secret's creation: the dialog's submit does not send the message again.
    expect(fetchMock).toHaveBeenCalledTimes(2);
    // The last finding is gone, so the panel is too; the next Send scans again.
    expect(screen.queryByRole("region", { name: "Secret-like text" })).not.toBeInTheDocument();
  });

  it("replaces the input of an ended session with New chat", async () => {
    const { user, onNewChat } = renderOnSession({ ended_at: "2026-12-13T11:00:00Z" });

    expect(screen.getByText("This agent session has ended")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Message" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "New chat" }));

    expect(onNewChat).toHaveBeenCalled();
  });

  it("offers no New chat for an ended session when it is given no way to start one", async () => {
    chat = new Chat({ sessionId: "s1" });
    render(<Harness />);
    const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
    await act(async () => {
      ws.open();
      ws.receive({
        type: "session",
        session: { ...HEADER, ended_at: "2026-12-13T11:00:00Z" },
        rows: [],
        proposals: [],
        open: [],
      });
    });
    expect(screen.getByText("This agent session has ended")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
  });
});
