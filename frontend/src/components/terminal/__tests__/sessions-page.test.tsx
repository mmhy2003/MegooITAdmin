import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory, type StubGuacClient } from "@/__tests__/helpers/stub-guacamole";
import { SessionsPage } from "@/components/terminal/sessions-page";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import { stubFactory, type StubTerminal } from "@/lib/terminal/__tests__/stub-terminal";
import type { TerminalStore } from "@/lib/terminal/store";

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

beforeEach(() => {
  installFakeWebSocket();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("SessionsPage", () => {
  it("says how to open a terminal or a desktop when none is open", () => {
    renderPage();
    expect(screen.getByText(/No terminals or desktops open/)).toHaveTextContent(
      "No terminals or desktops open. Open one from a server's page.",
    );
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
    expect(screen.getByText(/No terminals or desktops open/)).toBeInTheDocument();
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
    expect(screen.getByText(/No terminals or desktops open/)).toBeInTheDocument();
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
});
