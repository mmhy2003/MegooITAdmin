import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { AssistantPage } from "@/components/assistant/assistant-page";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import { useRefresh } from "@/hooks/use-refresh";
import type { SessionHeader, SessionPage } from "@/lib/assistant/api";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));
vi.mock("@/hooks/use-refresh", () => ({ useRefresh: vi.fn() }));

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

const PAGE: SessionPage = {
  items: [
    {
      id: "s1",
      title: "Disk on web-1",
      profile_name: "Ops",
      model: "gpt-x",
      started_at: "2026-12-13T10:00:00Z",
      ended_at: null,
      last_message_at: "2026-12-13T10:05:00Z",
      state: "idle",
    },
    {
      id: "s2",
      title: "Nginx",
      profile_name: "Ops",
      model: "gpt-x",
      started_at: "2026-12-13T09:00:00Z",
      ended_at: null,
      last_message_at: "2026-12-13T09:05:00Z",
      state: "idle",
    },
  ],
  next_before: null,
};

const ME = {
  user: { id: "u1", name: "Ada", email: "ada@example.com", platform_role: "owner" },
  password_changed_at: "2026-01-01T00:00:00Z",
  totp_confirmed_at: null,
  recovery_codes_left: 0,
  grants: [],
};

type Route = { method: string; path: string; status: number; body: unknown };

let routes: Route[] = [];
const fetchMock = vi.fn();
let replace: ReturnType<typeof vi.fn>;
let push: ReturnType<typeof vi.fn>;
let store: TerminalStore | null = null;

function route(method: string, path: string, body: unknown, status = 200) {
  routes.unshift({ method, path, status, body });
}

function calls(method: string, path: string): unknown[] {
  return fetchMock.mock.calls.filter(
    ([url, init]) => url === `/api${path}` && ((init as RequestInit)?.method ?? "GET") === method,
  );
}

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

function sockets(): FakeWebSocket[] {
  return FakeWebSocket.instances.filter((ws) => ws.url.endsWith("/api/ws/agent-session"));
}

/** The socket of the chat shown shows `header`. */
function show(header: Partial<SessionHeader> = {}) {
  const ws = sockets().at(-1)!;
  act(() => {
    ws.open();
    ws.receive({ type: "session", session: { ...HEADER, ...header }, rows: [], proposals: [], open: [] });
  });
}

function StoreProbe() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

function renderPage() {
  const view = render(
    <TerminalProvider>
      <StoreProbe />
      <AssistantPage />
    </TerminalProvider>,
  );
  return { ...view, user: userEvent.setup() };
}

beforeEach(() => {
  installFakeWebSocket();
  routes = [];
  route("GET", "/auth/me", ME);
  route("GET", "/server-groups", []);
  route("GET", "/servers", []);
  route("GET", "/agent-sessions", PAGE);
  route("GET", "/agent-sessions/profiles", [{ id: "p1", name: "Ops", model: "gpt-x" }]);
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const found = routes.find((r) => `/api${r.path}` === url && r.method === method);
    const headers = { "content-type": "application/json" };
    if (found === undefined) return Promise.resolve(new Response(JSON.stringify({ detail: "x" }), { status: 404 }));
    return Promise.resolve(new Response(JSON.stringify(found.body), { status: found.status, headers }));
  });
  vi.stubGlobal("fetch", fetchMock);
  replace = vi.fn();
  push = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push, replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  vi.mocked(useRefresh).mockReset();
  query("");
});

afterEach(() => {
  store = null;
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("AssistantPage", () => {
  it("shows the list beside the chat", async () => {
    query("session=s1");
    renderPage();
    expect(screen.getByRole("navigation", { name: "Agent sessions" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Chat" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Nginx/ })).toBeInTheDocument();
  });

  it("opens the chat of ?session=", async () => {
    query("session=s1");
    renderPage();
    const [ws] = sockets();
    act(() => ws.open());
    expect(ws.sent).toEqual([{ type: "watch", session_id: "s1", after: 0 }]);
    show();
    expect(await screen.findByRole("heading", { name: "Disk on web-1" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Message" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Disk on web-1/ })).toHaveAttribute("aria-current", "true");
  });

  it("opens the chat of ?session= at the moment of ?at=", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    query("session=s1&at=2026-12-13T10:01:00Z");
    renderPage();
    const row = { author_id: "u1", tool_call_id: null, input_tokens: null, output_tokens: null, cost_microusd: null };
    const [ws] = sockets();
    act(() => {
      ws.open();
      ws.receive({
        type: "session",
        session: HEADER,
        rows: [
          { ...row, seq: 1, role: "user", content: { text: "Check disk" }, created_at: "2026-12-13T10:00:00Z" },
          { ...row, seq: 2, role: "user", content: { text: "And memory" }, created_at: "2026-12-13T10:03:00Z" },
        ],
        proposals: [],
        open: [],
      });
    });

    expect(scroll.mock.contexts).toEqual([screen.getByText("And memory").closest("[data-row-time]")]);
  });

  it("a click on a session replaces the address", async () => {
    const { user } = renderPage();
    await user.click(await screen.findByRole("button", { name: /Nginx/ }));
    expect(replace).toHaveBeenCalledWith("/assistant?session=s2");
  });

  it("a new selection disposes the chat it replaces", async () => {
    query("session=s1");
    const { rerender } = renderPage();
    const [first] = sockets();
    act(() => first.open());
    query("session=s2");
    rerender(
      <TerminalProvider>
        <StoreProbe />
        <AssistantPage />
      </TerminalProvider>,
    );
    expect(first.closedByClient).toBe(true);
    expect(sockets()).toHaveLength(2);
  });

  it("New chat shows a new chat with the profile picker", async () => {
    const { user } = renderPage();
    expect(screen.queryByRole("textbox", { name: "Message" })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "New chat" }));
    expect(await screen.findByRole("heading", { name: "New chat" })).toBeInTheDocument();
    expect(await screen.findByRole("combobox", { name: "Agent profile" })).toBeInTheDocument();
  });

  it("a new chat's first message moves the address to its session", async () => {
    route("POST", "/agent-sessions", { ...HEADER, id: "s9", messages: [] });
    const { user } = renderPage();
    await user.click(await screen.findByRole("button", { name: "New chat" }));
    await user.type(await screen.findByRole("textbox", { name: "Message" }), "Check disk");
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/assistant?session=s9"));
    // The address now names the session: the same chat stays.
    const before = sockets().length;
    query("session=s9");
    await user.click(screen.getByRole("button", { name: /Nginx/ }));
    expect(sockets()).toHaveLength(before);
  });

  it("a new chat moves the address once, not on every piece of the reply", async () => {
    route("POST", "/agent-sessions", { ...HEADER, id: "s9", messages: [] });
    const { user } = renderPage();
    await user.click(await screen.findByRole("button", { name: "New chat" }));
    await user.type(await screen.findByRole("textbox", { name: "Message" }), "Check disk");
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/assistant?session=s9"));
    await act(async () => {});
    const replaces = replace.mock.calls.length;
    const lists = calls("GET", "/agent-sessions").length;
    const ws = sockets().at(-1)!;
    act(() => {
      ws.open();
      ws.receive({ type: "session", session: { ...HEADER, id: "s9", turn_in_progress: true }, rows: [], proposals: [], open: [] });
      for (const piece of ["Look", "ing ", "now"]) ws.receive({ type: "text", text: piece });
    });
    await act(async () => {});
    expect(replace.mock.calls.length).toBe(replaces);
    expect(calls("GET", "/agent-sessions")).toHaveLength(lists);
  });

  it("the plain address after a session shows no chat", async () => {
    query("session=s1");
    const { rerender } = renderPage();
    const [ws] = sockets();
    act(() => ws.open());
    show();
    expect(await screen.findByRole("heading", { name: "Disk on web-1" })).toBeInTheDocument();
    query("");
    rerender(
      <TerminalProvider>
        <StoreProbe />
        <AssistantPage />
      </TerminalProvider>,
    );
    expect(ws.closedByClient).toBe(true);
    expect(screen.queryByRole("heading", { name: "Disk on web-1" })).not.toBeInTheDocument();
  });

  it("the plain address after a new chat got its session shows no chat", async () => {
    route("POST", "/agent-sessions", { ...HEADER, id: "s9", messages: [] });
    const { user, rerender } = renderPage();
    await user.click(await screen.findByRole("button", { name: "New chat" }));
    await user.type(await screen.findByRole("textbox", { name: "Message" }), "Check disk");
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/assistant?session=s9"));
    const page = () => (
      <TerminalProvider>
        <StoreProbe />
        <AssistantPage />
      </TerminalProvider>
    );
    query("session=s9");
    rerender(page());
    query("");
    rerender(page());
    expect(screen.queryByRole("textbox", { name: "Message" })).not.toBeInTheDocument();
    expect(screen.getByText("Pick an agent session, or start a new chat.")).toBeInTheDocument();
  });

  it("says when there is no agent profile", async () => {
    route("GET", "/agent-sessions/profiles", []);
    renderPage();
    expect(await screen.findByText("No agent profile yet. The Owner adds one in Settings.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
  });

  it("says when the person may not start agent sessions", async () => {
    route("GET", "/agent-sessions/profiles", { detail: "forbidden" }, 403);
    renderPage();
    expect(await screen.findByText("You may not start agent sessions.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
  });

  it("someone else's session opened by its address is read-only", async () => {
    query("session=s7");
    renderPage();
    await waitFor(() => expect(calls("GET", "/auth/me").length).toBeGreaterThan(0));
    show({ id: "s7", user_id: "u2", title: "Their chat" });
    expect(await screen.findByRole("heading", { name: "Their chat" })).toBeInTheDocument();
    await act(async () => {});
    expect(screen.queryByRole("textbox", { name: "Message" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "End" })).not.toBeInTheDocument();
    // A tab of Sessions would offer the input and End, which the API refuses: the session stays on this page.
    expect(screen.queryByRole("button", { name: "Open in Sessions" })).not.toBeInTheDocument();
  });

  it("Open in Sessions opens the chat as a tab and goes to Sessions", async () => {
    query("session=s1");
    const { user } = renderPage();
    show();
    await user.click(await screen.findByRole("button", { name: "Open in Sessions" }));
    expect(store?.chatTabs().map((tab) => tab.chat.snapshot().sessionId)).toEqual(["s1"]);
    expect(push).toHaveBeenCalledWith("/sessions");
  });

  it("re-reads the list every 15 seconds", async () => {
    renderPage();
    await screen.findByRole("button", { name: /Nginx/ });
    expect(vi.mocked(useRefresh).mock.lastCall?.[1]).toBe(true);
    const before = calls("GET", "/agent-sessions").length;
    await act(async () => vi.mocked(useRefresh).mock.lastCall![0]());
    expect(calls("GET", "/agent-sessions")).toHaveLength(before + 1);
  });

  it("disposes its chat when it leaves", () => {
    query("session=s1");
    const { unmount } = renderPage();
    const [ws] = sockets();
    act(() => ws.open());
    unmount();
    expect(ws.closedByClient).toBe(true);
  });
});
