import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mockElementSize } from "@/__tests__/helpers/element-size";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { mockMatchMedia } from "@/__tests__/helpers/match-media";
import { stubGuacFactory, type StubGuacClient } from "@/__tests__/helpers/stub-guacamole";
import { server } from "@/components/dashboard/__tests__/fixtures";
import { SessionsPage } from "@/components/terminal/sessions-page";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import { apiFetch } from "@/lib/api";
import type { SessionHeader } from "@/lib/assistant/api";
import { DEFAULT_SETTINGS, wire, type LogSource } from "@/lib/logs/sources";
import { stubFactory, type StubTerminal } from "@/lib/terminal/__tests__/stub-terminal";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const A = "6f1c2a8e-4b3d-4e5f-9a0b-1c2d3e4f5a6b";
const WEB_01 = server("web-01", null, { id: A, can_view_logs: true });
const JOURNAL: LogSource = { kind: "journal", server_id: A, unit: "nginx.service", priority: null, this_boot: false };
const EMPTY_TEXT = "No terminals, desktops, log streams or chats open. Open one from a server's page.";

const CHAT_HEADER: SessionHeader = {
  id: "s1",
  user_id: "u1",
  agent_profile_id: "p1",
  profile_name: "Ops",
  backend: "litellm",
  model: "gpt-x",
  title: "Disk on web-01",
  started_at: "2026-12-13T10:00:00Z",
  ended_at: null,
  turn_in_progress: false,
  input_tokens: 0,
  output_tokens: 0,
  cost_microusd: null,
  write_ups: [],
};

let store: TerminalStore;
let terminals: StubTerminal[];
let clients: StubGuacClient[];

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

function renderPage() {
  const stub = stubFactory();
  terminals = stub.terminals;
  const guac = stubGuacFactory();
  clients = guac.clients;
  return render(
    <TerminalProvider createTerminal={stub.factory} createGuacClient={guac.factory}>
      <Grab />
      <SessionsPage />
    </TerminalProvider>,
  );
}

function lastSocket(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

/** Start opening a terminal on `name` as `ops`; the socket is left connecting. */
function begin(name: string, reason: string | null = null): Promise<unknown> {
  let result!: Promise<unknown>;
  act(() => {
    result = store.open({ serverId: `id-${name}`, serverName: name, account: "ops", reason });
  });
  return result;
}

/** Open a terminal on `name` that the socket accepts and opens. */
async function connect(name: string, idleSeconds = 900, reason: string | null = null): Promise<FakeWebSocket> {
  const result = begin(name, reason);
  const ws = lastSocket();
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({ type: "opened", session_id: `r-${name}`, idle_seconds: idleSeconds });
  });
  return ws;
}

/** Open a desktop on `name` as CORP\\ops that the socket accepts and opens. */
async function connectDesktop(name: string, protocol: "rdp" | "vnc" = "rdp"): Promise<FakeWebSocket> {
  let result!: Promise<unknown>;
  const info = { serverId: `id-${name}`, serverName: name, protocol, accountId: "a-1", accountLabel: "CORP\\ops" };
  act(() => {
    result = store.openDesktop({ ...info, reason: null }, { width: 1280, height: 720, dpi: 96 });
  });
  const ws = lastSocket();
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({ type: "opened", session_id: `r-${name}`, protocol, idle_seconds: 900 });
  });
  return ws;
}

/** Let the stub factory's promise settle, so the terminal is made and opened. */
async function settle() {
  await act(async () => {});
}

/** Let the desktop's client and the Guacamole library load settle. */
async function settleDesktop() {
  await act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/** Open a log tab of nginx on web-01. */
function openLogs(): string {
  let result!: ReturnType<TerminalStore["openLogs"]>;
  act(() => {
    result = store.openLogs({ sources: [JOURNAL], settings: DEFAULT_SETTINGS });
  });
  if (!result.ok) throw new Error(result.detail);
  return result.id;
}

/** The log sockets, in the order their tabs were opened. */
function logSockets(): FakeWebSocket[] {
  return FakeWebSocket.instances.filter((w) => w.url.endsWith("/api/ws/logs"));
}

/** The ⧉ button of the tab titled `title`. */
function besideButton(title: string): HTMLElement {
  return screen.getByRole("button", { name: `Show ${title} beside` });
}

/** The pane of the tab whose name matches `name`. */
function paneOf(name: RegExp): HTMLElement {
  const tab = screen.getByRole("tab", { name });
  return document.getElementById(tab.getAttribute("aria-controls")!)!;
}

let restore: () => void;
beforeEach(() => {
  HTMLElement.prototype.setPointerCapture ??= () => {};
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    cb(0);
    return 0;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
  installFakeWebSocket();
  restore = mockElementSize();
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/servers") return [WEB_01];
    throw new Error(`unexpected ${path}`);
  });
});

afterEach(() => {
  restore();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("SessionsPage", () => {
  it("says how to open a terminal, a desktop, a log stream or a chat when none is open", () => {
    renderPage();
    expect(screen.getByText(/No terminals, desktops, log streams or chats open/)).toHaveTextContent(EMPTY_TEXT);
    expect(screen.getByRole("link", { name: /server's page/ })).toHaveAttribute("href", "/servers");
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
  });

  it("shows a terminal that is connecting", () => {
    renderPage();
    void begin("web-1");
    expect(screen.getByRole("tab", { name: /web-1.*ops.*Connecting/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Connecting to web-1 as ops…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Disconnect" })).not.toBeInTheDocument();
  });

  it("shows the info bar of a connected terminal, and sends what is typed", async () => {
    renderPage();
    const ws = await connect("web-1", 900, "Disk full");
    await settle();
    const bar = screen.getByRole("region", { name: "Session" });
    expect(within(bar).getByText("web-1")).toBeInTheDocument();
    expect(within(bar).getByText("ops")).toBeInTheDocument();
    expect(within(bar).getByText("Disk full")).toBeInTheDocument();
    expect(within(bar).getByText(/Open 0:00/)).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "Disconnect" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /web-1.*Connected/ })).toBeInTheDocument();

    const [terminal] = terminals;
    expect(terminal.opened).toHaveLength(1);
    expect(screen.getByTestId("terminal").contains(terminal.opened[0])).toBe(true);
    act(() => terminal.type("ls\r"));
    expect(new TextDecoder().decode(ws.binary[0])).toBe("ls\r");
  });

  it("warns once the idle end is a minute away, and counts down", async () => {
    vi.useFakeTimers();
    renderPage();
    await connect("web-1", 90);
    await settle();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(31_000));
    expect(screen.getByRole("status")).toHaveTextContent("Ends in 0:59 without typing.");
    act(() => vi.advanceTimersByTime(17_000));
    expect(screen.getByRole("status")).toHaveTextContent("Ends in 0:42 without typing.");
    act(() => terminals[0].type("x"));
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("shows how a shell ended, and reconnects with a new socket", async () => {
    const user = userEvent.setup();
    renderPage();
    const ws = await connect("web-1");
    act(() => ws.receive({ type: "ended", reason: "exited", exit_status: 0, duration_seconds: 75 }));
    const overlay = screen.getByRole("alertdialog", { name: "Session ended" });
    expect(within(overlay).getByText("The shell ended.")).toBeInTheDocument();
    expect(within(overlay).getByText("Exit status 0")).toBeInTheDocument();
    expect(within(overlay).getByText("Lasted 1:15")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /web-1.*Ended/ })).toBeInTheDocument();

    await user.click(within(overlay).getByRole("button", { name: "Reconnect" }));
    expect(FakeWebSocket.instances).toHaveLength(2);
    expect(lastSocket()).not.toBe(ws);
    expect(screen.getByText("Connecting to web-1 as ops…")).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("says when a session ended for being idle, or when the connection was lost", async () => {
    const user = userEvent.setup();
    renderPage();
    const first = await connect("web-1");
    act(() => first.receive({ type: "ended", reason: "idle", exit_status: null, duration_seconds: 900 }));
    expect(screen.getByText(/nothing was typed for the group's idle timeout/)).toBeInTheDocument();
    expect(screen.queryByText(/Exit status/)).not.toBeInTheDocument();

    const second = await connect("web-2");
    await settle();
    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(second.closedByClient).toBe(true);
    expect(screen.getByText("The connection to MegooITAdmin was lost.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reconnect" })).toBeInTheDocument();
  });

  it("shows a failed connection with Close", async () => {
    const user = userEvent.setup();
    renderPage();
    const ws = await connect("web-1");
    act(() => ws.receive({ type: "ended", reason: "exited", exit_status: 0, duration_seconds: 5 }));
    await user.click(screen.getByRole("button", { name: "Reconnect" }));
    const again = lastSocket();
    await act(async () => {
      again.open();
      again.receive({ type: "failed", detail: "key_refused" });
    });
    const overlay = screen.getByRole("alertdialog", { name: "Could not connect" });
    expect(within(overlay).getByText(/refused the platform's key for this account/)).toBeInTheDocument();
    expect(within(overlay).queryByRole("button", { name: "Reconnect" })).not.toBeInTheDocument();
    await user.click(within(overlay).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(screen.getByText(/No terminals, desktops, log streams or chats open/)).toBeInTheDocument();
  });

  it("keeps a terminal when another tab is shown, and attaches it again", async () => {
    const user = userEvent.setup();
    renderPage();
    await connect("web-1");
    await settle();
    await connect("web-2");
    await settle();
    const [first, second] = terminals;
    const panel = () => screen.getByTestId("terminal");
    expect(panel().contains(second.opened[0])).toBe(true);
    expect(first.opened[0].isConnected).toBe(false);
    expect(first.disposed).toBe(false);

    await user.click(screen.getByRole("tab", { name: /web-1/ }));
    expect(screen.getByRole("tab", { name: /web-1/ })).toHaveAttribute("aria-selected", "true");
    expect(panel().contains(first.opened[0])).toBe(true);
    expect(second.opened[0].isConnected).toBe(false);
    expect(second.disposed).toBe(false);
    expect(first.opened).toHaveLength(1);
    expect(first.focused).toBeGreaterThan(0);
  });

  it("fits the terminal when its element is resized", async () => {
    const observers: (() => void)[] = [];
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(callback: () => void) {
          observers.push(callback);
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    renderPage();
    await connect("web-1");
    await settle();
    const [terminal] = terminals;
    const before = terminal.fit.mock.calls.length;
    act(() => observers.forEach((callback) => callback()));
    expect(terminal.fit.mock.calls.length).toBeGreaterThan(before);
  });

  it("closes a tab with its close button, ending its session", async () => {
    const user = userEvent.setup();
    renderPage();
    const ws = await connect("web-1");
    await settle();
    await user.click(screen.getByRole("button", { name: "Close web-1 as ops" }));
    expect(ws.closedByClient).toBe(true);
    expect(terminals[0].disposed).toBe(true);
    expect(screen.getByText(/No terminals, desktops, log streams or chats open/)).toBeInTheDocument();
  });

  it("closes an ended terminal from its overlay", async () => {
    const user = userEvent.setup();
    renderPage();
    await connect("web-1");
    const ws = await connect("web-2");
    act(() => ws.receive({ type: "ended", reason: "exited", exit_status: 1, duration_seconds: 3 }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Close" }));
    expect(screen.getAllByRole("tab")).toHaveLength(1);
    expect(screen.getByRole("tab", { name: /web-1/ })).toHaveAttribute("aria-selected", "true");
  });

  it("shows a terminal and a desktop as tabs, the desktop's with its account and protocol, and switches", async () => {
    const user = userEvent.setup();
    renderPage();
    await connect("web-1");
    await settle();
    await connectDesktop("win-1");
    await settleDesktop();

    const desktopTab = screen.getByRole("tab", { name: /win-1.*CORP\\ops.*RDP.*Connected/ });
    expect(desktopTab).toHaveAttribute("aria-selected", "true");
    expect(within(desktopTab).getByText("RDP")).toBeInTheDocument();
    const terminalTab = screen.getByRole("tab", { name: /web-1.*ops.*Connected/ });
    expect(within(terminalTab).queryByText("RDP")).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Desktop" })).toBeInTheDocument();
    expect(screen.getByTestId("desktop").contains(clients[0].display.element)).toBe(true);
    expect(screen.queryByTestId("terminal")).not.toBeInTheDocument();

    await user.click(terminalTab);
    expect(terminalTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("terminal").contains(terminals[0].opened[0])).toBe(true);
    expect(screen.queryByTestId("desktop")).not.toBeInTheDocument();
    expect(clients[0].display.element.isConnected).toBe(false);

    await user.click(desktopTab);
    expect(screen.getByTestId("desktop").contains(clients[0].display.element)).toBe(true);
  });

  it("shows a VNC badge on a VNC desktop's tab", async () => {
    renderPage();
    await connectDesktop("lin-1", "vnc");
    expect(within(screen.getByRole("tab", { name: /lin-1/ })).getByText("VNC")).toBeInTheDocument();
  });

  it("titles a log tab with its server, its source and LOGS", async () => {
    renderPage();
    openLogs();
    await act(async () => {});
    const tab = screen.getByRole("tab", { name: /web-01.*Journal · nginx\.service.*LOGS/ });
    expect(tab).toHaveAttribute("aria-selected", "true");
    expect(within(tab).getByText("LOGS")).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/servers");
    expect(screen.getByRole("button", { name: "Close logs of web-01" })).toBeInTheDocument();
  });

  it("draws a log tab's pane, which follows its lines", async () => {
    renderPage();
    openLogs();
    await act(async () => {});
    const ws = FakeWebSocket.instances.find((w) => w.url.endsWith("/api/ws/logs"))!;
    act(() => ws.open());
    act(() => ws.receive({ type: "subscribed", sources: [{ id: "s0", source: wire(JOURNAL) }], denied: [] }));
    act(() => {
      const lines = [{ seq: 1, time: "2026-11-28T09:00:00Z", text: "nginx up" }];
      ws.receive({ type: "lines", source: "s0", lines, backlog: true });
    });
    const panel = screen.getByRole("tabpanel");
    expect(within(panel).getByText("nginx up")).toBeInTheDocument();
    expect(within(panel).getByRole("link", { name: "Open in Logs" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /web-01.*Live/ })).toBeInTheDocument();
  });

  it("closes a log tab with its close button, closing its socket", async () => {
    const user = userEvent.setup();
    renderPage();
    openLogs();
    await act(async () => {});
    const ws = FakeWebSocket.instances.find((w) => w.url.endsWith("/api/ws/logs"))!;
    await user.click(screen.getByRole("button", { name: "Close logs of web-01" }));
    expect(ws.closedByClient).toBe(true);
    expect(screen.getByText(/No terminals, desktops, log streams or chats open/)).toHaveTextContent(EMPTY_TEXT);
  });

  it("titles a chat tab with its title and CHAT, and draws its chat", async () => {
    renderPage();
    act(() => void store.openChat({ sessionId: "s1" }));
    await act(async () => {});
    const ws = FakeWebSocket.instances.find((w) => w.url.endsWith("/api/ws/agent-session"))!;
    await act(async () => {
      ws.open();
      ws.receive({ type: "session", session: CHAT_HEADER, rows: [], proposals: [], open: [] });
    });

    const tab = screen.getByRole("tab", { name: /Disk on web-01.*CHAT.*Idle/ });
    expect(tab).toHaveAttribute("aria-selected", "true");
    expect(within(tab).getByText("CHAT")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close chat Disk on web-01" })).toBeInTheDocument();
    const panel = paneOf(/Disk on web-01/);
    expect(within(panel).getByRole("link", { name: "Open in Assistant" })).toHaveAttribute(
      "href",
      "/assistant?session=s1",
    );
  });

  it("titles a new chat about a server after it", async () => {
    renderPage();
    act(() => void store.openChat({ about: { serverId: A, serverName: "web-01" } }));
    await act(async () => {});
    expect(screen.getByRole("tab", { name: /About web-01.*CHAT.*New chat/ })).toBeInTheDocument();
  });

  describe("the + menu", () => {
    /** Open the + menu; the names of its entries. */
    async function openPlus(user: ReturnType<typeof userEvent.setup>) {
      await user.click(screen.getByRole("button", { name: "Open beside" }));
      return (await screen.findAllByRole("menuitem")).map((item) => item.textContent);
    }

    it("is titled with the focused pane's server, read again when it opens", async () => {
      const user = userEvent.setup();
      const web1 = server("web-1", null, { connection_settings: { username: "megoo", terminal_accounts: ["ops"] } });
      vi.mocked(apiFetch).mockImplementation(async (path: string) => {
        if (path === "/servers") return [WEB_01, web1];
        throw new Error(`unexpected ${path}`);
      });
      renderPage();
      await connect("web-1");
      await settle();
      const reads = () => vi.mocked(apiFetch).mock.calls.filter(([path]) => path === "/servers").length;
      const before = reads();

      expect(await openPlus(user)).toContain("Terminal");
      expect(screen.getByText("On web-1")).toBeInTheDocument();
      expect(reads()).toBe(before + 1);
    });

    it("uses a log tab's server when it is focused", async () => {
      const user = userEvent.setup();
      renderPage();
      await connect("web-1");
      openLogs();
      await act(async () => {});

      expect(await openPlus(user)).toEqual(["Logs", "Assistant", "Another server…"]);
      expect(screen.getByText("On web-01")).toBeInTheDocument();
    });

    it("uses the server a focused chat is about", async () => {
      const user = userEvent.setup();
      renderPage();
      await connect("web-1");
      act(() => void store.openChat({ about: { serverId: A, serverName: "web-01" } }));
      await act(async () => {});

      expect(await openPlus(user)).toEqual(["Logs", "Assistant", "Another server…"]);
      expect(screen.getByText("On web-01")).toBeInTheDocument();
    });

    it("offers only another server when the focused pane's server is not known", async () => {
      const user = userEvent.setup();
      renderPage();
      await connect("web-9");
      await settle();

      expect(await openPlus(user)).toEqual(["Another server…"]);
      expect(screen.queryByText(/^On /)).not.toBeInTheDocument();
    });
  });

  describe("split view", () => {
    it("shows a terminal, a desktop and a journal side by side", async () => {
      const user = userEvent.setup();
      renderPage();
      await connect("web-1");
      await settle();
      await connectDesktop("win-1");
      await settleDesktop();
      const logs = openLogs();
      await act(async () => {});
      await user.click(besideButton("web-1"));
      await user.click(besideButton("win-1"));

      const panels = screen.getAllByRole("tabpanel");
      expect(panels).toHaveLength(3);
      expect(panels[0]).toHaveAttribute("aria-labelledby", screen.getByRole("tab", { name: /web-1/ }).id);
      expect(within(panels[0]).getByTestId("terminal").contains(terminals[0].opened[0])).toBe(true);
      expect(within(panels[1]).getByTestId("desktop").contains(clients[0].display.element)).toBe(true);
      expect(panels[2]).toHaveAttribute("id", `session-panel-${logs}`);
      expect(within(panels[2]).getByRole("link", { name: "Open in Logs" })).toBeInTheDocument();
      expect(screen.getAllByRole("separator", { name: "Resize panes" })).toHaveLength(2);
      for (const tab of screen.getAllByRole("tab")) expect(tab).toHaveAttribute("aria-selected", "true");
    });

    it("adds a tab beside the shown one with ⧉, which shows its pressed state", async () => {
      const user = userEvent.setup();
      renderPage();
      await connect("web-1");
      await connect("web-2");
      expect(besideButton("web-1")).toHaveAttribute("aria-pressed", "false");
      expect(besideButton("web-2")).toHaveAttribute("aria-pressed", "true");

      await user.click(besideButton("web-1"));
      expect(besideButton("web-1")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getAllByRole("tabpanel")).toHaveLength(2);
      expect(screen.getByRole("tab", { name: /web-1/ })).toHaveAttribute("aria-selected", "true");
      expect(screen.getByRole("tab", { name: /web-2/ })).toHaveAttribute("aria-selected", "true");
      expect(paneOf(/web-1/)).toHaveClass("border-ring");
      expect(paneOf(/web-2/)).not.toHaveClass("border-ring");

      await user.click(besideButton("web-1"));
      expect(besideButton("web-1")).toHaveAttribute("aria-pressed", "false");
      expect(screen.getAllByRole("tabpanel")).toHaveLength(1);
    });

    it("disables ⧉ when three panes are shown, and on the only one shown", async () => {
      const user = userEvent.setup();
      renderPage();
      await connect("web-1");
      await connect("web-2");
      await connect("web-3");
      await connect("web-4");
      expect(besideButton("web-4")).toBeDisabled();
      expect(besideButton("web-4")).toHaveAttribute("title", "The only pane shown");

      await user.click(besideButton("web-1"));
      await user.click(besideButton("web-2"));
      expect(screen.getAllByRole("tabpanel")).toHaveLength(3);
      expect(besideButton("web-3")).toBeDisabled();
      expect(besideButton("web-3")).toHaveAttribute("title", "Three panes are shown already");
      expect(besideButton("web-4")).toBeEnabled();
    });

    it("shows a tab alone when it is clicked", async () => {
      const user = userEvent.setup();
      renderPage();
      await connect("web-1");
      await connect("web-2");
      await user.click(besideButton("web-1"));
      expect(screen.getAllByRole("tabpanel")).toHaveLength(2);

      await user.click(screen.getByRole("tab", { name: /web-2/ }));
      expect(screen.getAllByRole("tabpanel")).toHaveLength(1);
      const tab = screen.getByRole("tab", { name: /web-2/ });
      expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", tab.id);
      expect(screen.getByRole("tab", { name: /web-1/ })).toHaveAttribute("aria-selected", "false");
    });

    it("focuses a pane on a pointer down in it", async () => {
      const user = userEvent.setup();
      renderPage();
      await connect("web-1");
      await settle();
      await connect("web-2");
      await settle();
      await user.click(besideButton("web-1"));
      expect(paneOf(/web-1/)).toHaveClass("border-ring");
      const before = terminals[1].focused;

      fireEvent.pointerDown(within(paneOf(/web-2/)).getByTestId("terminal"));
      expect(paneOf(/web-2/)).toHaveClass("border-ring");
      expect(paneOf(/web-1/)).toHaveClass("border-transparent");
      expect(store.snapshot().activeId).toBe(paneOf(/web-2/).id.replace("session-panel-", ""));
      expect(terminals[1].focused).toBeGreaterThan(before);
    });

    it("tells a shown log tab that someone is active when the terminal is typed in, not a hidden one", async () => {
      renderPage();
      openLogs();
      const shownLogs = openLogs();
      await act(async () => {});
      const [hiddenWs, shownWs] = logSockets();
      act(() => {
        hiddenWs.open();
        shownWs.open();
      });
      await connect("web-1");
      await settle();
      act(() => void store.toggleShown(shownLogs));
      expect(screen.getAllByRole("tabpanel")).toHaveLength(2);

      fireEvent.keyDown(screen.getByTestId("terminal"), { key: "a" });
      expect(shownWs.sent).toContainEqual({ type: "active" });
      expect(hiddenWs.sent).not.toContainEqual({ type: "active" });
    });

    it("resizes the panes when a divider is dragged", async () => {
      renderPage();
      await connect("web-1");
      await connect("web-2");
      act(() => void store.toggleShown(store.snapshot().sessions[0].id));
      const separator = screen.getByRole("separator", { name: "Resize panes" });
      fireEvent.pointerDown(separator, { pointerId: 1, clientX: 400 });
      fireEvent.pointerMove(separator, { pointerId: 1, clientX: 480 });
      fireEvent.pointerUp(separator, { pointerId: 1, clientX: 480 });
      const [left, right] = store.snapshot().sizes;
      expect(left).toBeCloseTo(0.6);
      expect(right).toBeCloseTo(0.4);
    });

    it("shows only the focused pane and no ⧉ below 1024 px", async () => {
      mockMatchMedia({ width: 800 });
      renderPage();
      await connect("web-1");
      await connect("web-2");
      act(() => void store.toggleShown(store.snapshot().sessions[0].id));
      expect(store.snapshot().shownIds).toHaveLength(2);

      expect(screen.getAllByRole("tabpanel")).toHaveLength(1);
      const tab = screen.getByRole("tab", { name: /web-1/ });
      expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", tab.id);
      expect(screen.queryByRole("button", { name: /^Show .* beside$/ })).not.toBeInTheDocument();
      expect(screen.queryByRole("separator")).not.toBeInTheDocument();
    });
  });
});
