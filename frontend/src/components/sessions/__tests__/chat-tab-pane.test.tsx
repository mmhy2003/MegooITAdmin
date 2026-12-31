import { act, render, screen } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { ChatTabPane } from "@/components/sessions/chat-tab-pane";
import { TerminalProvider, useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { apiFetch } from "@/lib/api";
import type { SessionHeader } from "@/lib/assistant/api";
import type { ChatTabSnapshot, ChatTabTarget } from "@/lib/assistant/tab";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

let store: TerminalStore;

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

/** Opens one chat tab on `target` and draws its pane from the workspace's snapshot. */
function Workspace({ target }: { target: ChatTabTarget }) {
  const current = useTerminalStore();
  const { sessions } = useTerminals();
  useEffect(() => {
    store = current;
    if (current.snapshot().sessions.length === 0) current.openChat(target);
  }, [current, target]);
  const tab = sessions.find((s): s is ChatTabSnapshot => s.kind === "chat");
  return tab ? <ChatTabPane snapshot={tab} /> : null;
}

async function renderPane(target: ChatTabTarget) {
  render(
    <TerminalProvider>
      <Workspace target={target} />
    </TerminalProvider>,
  );
  await act(async () => {});
}

beforeEach(() => {
  installFakeWebSocket();
  vi.mocked(apiFetch).mockReset();
  // The chat's secret scopes and profiles stay unread here.
  vi.mocked(apiFetch).mockImplementation(() => new Promise(() => {}));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ChatTabPane", () => {
  it("draws the tab's chat as a chat of Sessions, which opens in the Assistant", async () => {
    await renderPane({ sessionId: "s1" });
    const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
    await act(async () => {
      ws.open();
      ws.receive({ type: "session", session: HEADER, rows: [], proposals: [], open: [] });
    });
    expect(screen.getByRole("link", { name: "Open in Assistant" })).toHaveAttribute("href", "/assistant?session=s1");
    expect(screen.queryByRole("button", { name: "Open in Sessions" })).not.toBeInTheDocument();
  });

  it("New chat of an ended session opens a new chat tab about the same server", async () => {
    await renderPane({ sessionId: "s1", about: { serverId: "srv1", serverName: "web-1" } });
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
    await act(async () => screen.getByRole("button", { name: "New chat" }).click());
    const tabs = store.snapshot().sessions.filter((s): s is ChatTabSnapshot => s.kind === "chat");
    expect(tabs.map((t) => [t.sessionId, t.about?.serverName])).toEqual([
      ["s1", "web-1"],
      [null, "web-1"],
    ]);
    expect(store.snapshot().activeId).toBe(tabs[1].id);
  });

  it("draws nothing when its tab is gone", () => {
    const gone: ChatTabSnapshot = {
      kind: "chat",
      id: "gone",
      sessionId: null,
      title: "New chat",
      state: "new",
      about: null,
    };
    const { container } = render(
      <TerminalProvider>
        <ChatTabPane snapshot={gone} />
      </TerminalProvider>,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
