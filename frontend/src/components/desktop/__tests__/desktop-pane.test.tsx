import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory, type StubGuacClient } from "@/__tests__/helpers/stub-guacamole";
import { DesktopPane } from "@/components/desktop/desktop-pane";
import { TerminalProvider, useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { CLIPBOARD_MAX } from "@/lib/desktop/clipboard";
import { listDrive } from "@/lib/desktop/drive";
import { DesktopSession, type DesktopInfo } from "@/lib/desktop/session";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/desktop/drive", async (orig) => ({
  ...(await orig<typeof import("@/lib/desktop/drive")>()),
  listDrive: vi.fn(),
}));

const INFO: DesktopInfo = {
  serverId: "s-1",
  serverName: "win-1",
  protocol: "rdp",
  accountId: "a-1",
  accountLabel: "CORP\\ops",
  reason: "patch",
};
const SIZE = { width: 1280, height: 720, dpi: 96 };

let store: TerminalStore;
let clients: StubGuacClient[];

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

/** The pane of the active desktop, as the Sessions page shows it. */
function ActivePane({ focused }: { focused: boolean }) {
  const { sessions, activeId } = useTerminals();
  const active = sessions.find((s) => s.id === activeId);
  return active?.kind === "desktop" ? <DesktopPane key={active.id} snapshot={active} focused={focused} /> : null;
}

/** Render the pane, focused or not; `setFocused` re-renders it with the other. */
function renderPane(focused = true) {
  const stub = stubGuacFactory();
  clients = stub.clients;
  const tree = (f: boolean) => (
    <TerminalProvider createGuacClient={stub.factory}>
      <Grab />
      <ActivePane focused={f} />
    </TerminalProvider>
  );
  const view = render(tree(focused));
  return { ...view, setFocused: (f: boolean) => view.rerender(tree(f)) };
}

function lastSocket(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

/** Start opening the desktop; the socket is left connecting. */
function begin(info: DesktopInfo = INFO): Promise<unknown> {
  let result!: Promise<unknown>;
  act(() => {
    result = store.openDesktop(info, SIZE);
  });
  return result;
}

/** Open the desktop, accepted and opened by the socket, with its client made. */
async function connect(
  info: DesktopInfo = INFO,
  idleSeconds = 900,
  allows = { clipboard: true, drive: true },
): Promise<FakeWebSocket> {
  const result = begin(info);
  const ws = lastSocket();
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({
      type: "opened",
      session_id: "r-1",
      protocol: info.protocol,
      idle_seconds: idleSeconds,
      ...allows,
    });
  });
  await act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 0));
  });
  return ws;
}

/** A paste of `text` into the element. */
function paste(el: HTMLElement, text: string): void {
  const event = new Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "clipboardData", { value: { getData: () => text } });
  fireEvent(el, event);
}

/** A browser clipboard whose permissions are `state`. */
function stubBrowserClipboard(state: PermissionState) {
  const clipboard = { readText: vi.fn(async () => ""), writeText: vi.fn(async () => undefined) };
  vi.stubGlobal("navigator", {
    ...navigator,
    clipboard,
    permissions: { query: vi.fn(async () => ({ state })) },
  });
  return clipboard;
}

beforeEach(() => {
  installFakeWebSocket();
  vi.mocked(listDrive).mockReset();
  vi.mocked(listDrive).mockReturnValue(new Promise(() => {}));
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("DesktopPane", () => {
  it("takes the keyboard when its pane is focused", async () => {
    const focus = vi.spyOn(DesktopSession.prototype, "focus");
    renderPane(true);
    await connect();
    expect(focus).toHaveBeenCalled();
  });

  it("does not take the keyboard when its pane is not focused", async () => {
    const focus = vi.spyOn(DesktopSession.prototype, "focus");
    renderPane(false);
    await connect();
    expect(focus).not.toHaveBeenCalled();
  });

  it("takes the keyboard when its pane becomes focused", async () => {
    const focus = vi.spyOn(DesktopSession.prototype, "focus");
    const { setFocused } = renderPane(false);
    await connect();
    focus.mockClear();
    setFocused(true);
    expect(focus).toHaveBeenCalled();
  });

  it("says it is connecting, with no toolbar actions", () => {
    renderPane();
    void begin();
    expect(screen.getByText("Connecting to win-1 as CORP\\ops…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Disconnect" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ctrl+Alt+Del" })).not.toBeInTheDocument();
  });

  it("shows the toolbar of a connected desktop and its screen", async () => {
    renderPane();
    await connect();
    const bar = screen.getByRole("region", { name: "Desktop" });
    expect(within(bar).getByText("win-1")).toBeInTheDocument();
    expect(within(bar).getByText("CORP\\ops")).toBeInTheDocument();
    expect(within(bar).getByText("RDP")).toBeInTheDocument();
    expect(within(bar).getByText("Recorded")).toBeInTheDocument();
    expect(within(bar).getByText("Idle 15:00")).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "Clipboard" })).toHaveAttribute("aria-pressed", "false");
    expect(within(bar).getByRole("button", { name: "Shared drive" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByTestId("desktop").contains(clients[0].display.element)).toBe(true);
  });

  it("counts down to the idle end", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    renderPane();
    await connect(INFO, 90);
    act(() => vi.advanceTimersByTime(31_000));
    expect(screen.getByText("Idle 0:59")).toBeInTheDocument();
  });

  it("sends Ctrl+Alt+Del through the session", async () => {
    const user = userEvent.setup();
    renderPane();
    await connect();
    await user.click(screen.getByRole("button", { name: "Ctrl+Alt+Del" }));
    expect(clients[0].keys).toEqual([
      [1, 0xffe3],
      [1, 0xffe9],
      [1, 0xffff],
      [0, 0xffff],
      [0, 0xffe9],
      [0, 0xffe3],
    ]);
  });

  it("fits the desktop to its element when it is resized", async () => {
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
    renderPane();
    await connect();
    const fit = vi.spyOn(store.session(store.snapshot().activeId as string) as DesktopSession, "fit");
    act(() => observers.forEach((callback) => callback()));
    expect(fit).toHaveBeenCalled();
  });

  it("says while an Owner watches, and stops saying it when they leave", async () => {
    renderPane();
    const ws = await connect();
    expect(screen.queryByText("An Owner is watching this desktop.")).not.toBeInTheDocument();
    act(() => ws.receive({ type: "watchers", count: 1 }));
    expect(screen.getByRole("status")).toHaveTextContent("An Owner is watching this desktop.");
    act(() => ws.receive({ type: "watchers", count: 0 }));
    expect(screen.queryByText("An Owner is watching this desktop.")).not.toBeInTheDocument();
  });

  it("disconnects", async () => {
    const user = userEvent.setup();
    renderPane();
    const ws = await connect();
    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(ws.closedByClient).toBe(true);
    expect(screen.getByRole("alertdialog", { name: "Session ended" })).toHaveTextContent(
      "The connection to MegooITAdmin was lost.",
    );
  });

  it("says an Owner ended the desktop, with their note, and reconnects", async () => {
    const user = userEvent.setup();
    renderPane();
    const ws = await connect();
    act(() => ws.receive({ type: "ended", reason: "terminated", duration_seconds: 75, note: "Maintenance" }));
    const overlay = screen.getByRole("alertdialog", { name: "Session ended" });
    expect(within(overlay).getByText("An Owner ended this session.")).toBeInTheDocument();
    expect(within(overlay).getByText("Note: Maintenance")).toBeInTheDocument();
    expect(within(overlay).getByText("Lasted 1:15")).toBeInTheDocument();

    await user.click(within(overlay).getByRole("button", { name: "Reconnect" }));
    expect(FakeWebSocket.instances).toHaveLength(2);
    expect(screen.getByText("Connecting to win-1 as CORP\\ops…")).toBeInTheDocument();
  });

  it("shows a failure with Close and no Reconnect", async () => {
    const user = userEvent.setup();
    renderPane();
    const ws = await connect();
    act(() => ws.receive({ type: "ended", reason: "idle", duration_seconds: 900, note: null }));
    await user.click(screen.getByRole("button", { name: "Reconnect" }));
    const again = lastSocket();
    await act(async () => {
      again.open();
      again.receive({ type: "failed", detail: "sign_in_refused" });
    });
    const overlay = screen.getByRole("alertdialog", { name: "Could not connect" });
    expect(within(overlay).getByText("The server refused the account's password.")).toBeInTheDocument();
    expect(within(overlay).queryByRole("button", { name: "Reconnect" })).not.toBeInTheDocument();
    await user.click(within(overlay).getByRole("button", { name: "Close" }));
    expect(store.snapshot().sessions).toHaveLength(0);
  });

  it("shows a refusal on reconnect in the tab", async () => {
    const user = userEvent.setup();
    renderPane();
    const ws = await connect();
    act(() => ws.receive({ type: "ended", reason: "idle", duration_seconds: 900, note: null }));
    await user.click(screen.getByRole("button", { name: "Reconnect" }));
    const again = lastSocket();
    await act(async () => {
      again.open();
      again.receive({ type: "refused", detail: "outside_allowed_hours" });
    });
    expect(screen.getByRole("alertdialog", { name: "Could not connect" })).toHaveTextContent(
      "Desktops on this group are allowed only during its hours.",
    );
  });

  it("shows a VNC badge for a VNC desktop", async () => {
    renderPane();
    await connect({ ...INFO, protocol: "vnc", accountLabel: "VNC password" });
    expect(within(screen.getByRole("region", { name: "Desktop" })).getByText("VNC")).toBeInTheDocument();
  });

  it("offers neither the clipboard nor the drive when the group allows neither", async () => {
    renderPane();
    await connect(INFO, 900, { clipboard: false, drive: false });
    const bar = screen.getByRole("region", { name: "Desktop" });
    expect(within(bar).queryByRole("button", { name: "Clipboard" })).not.toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "Shared drive" })).not.toBeInTheDocument();
  });

  it("opens and closes the clipboard box and the Shared drive panel from the toolbar", async () => {
    const user = userEvent.setup();
    renderPane();
    await connect();
    const bar = screen.getByRole("region", { name: "Desktop" });
    await user.click(within(bar).getByRole("button", { name: "Clipboard" }));
    expect(within(bar).getByRole("button", { name: "Clipboard" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("region", { name: "Clipboard" })).toBeInTheDocument();

    await user.click(within(bar).getByRole("button", { name: "Shared drive" }));
    expect(screen.getByRole("region", { name: "Shared drive" })).toBeInTheDocument();
    expect(listDrive).toHaveBeenCalledWith("r-1", "/");

    await user.click(within(bar).getByRole("button", { name: "Clipboard" }));
    await user.click(within(bar).getByRole("button", { name: "Shared drive" }));
    expect(screen.queryByRole("region", { name: "Clipboard" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Shared drive" })).not.toBeInTheDocument();
  });

  it("sends text pasted into the screen to the desktop's clipboard", async () => {
    renderPane();
    await connect();
    paste(screen.getByTestId("desktop"), "pasted");
    expect(clients[0].clipboardStreams.map((stream) => stream.text())).toEqual(["pasted"]);
  });

  it("opens the clipboard box to say a pasted text was too long", async () => {
    renderPane();
    await connect();
    paste(screen.getByTestId("desktop"), "a".repeat(CLIPBOARD_MAX + 1));
    expect(clients[0].clipboardStreams).toHaveLength(0);
    expect(within(screen.getByRole("region", { name: "Clipboard" })).getByRole("alert")).toHaveTextContent(
      "The pasted text is longer than 256 KiB, so it was not sent.",
    );
  });

  it("sends nothing pasted when the group does not allow the clipboard", async () => {
    renderPane();
    await connect(INFO, 900, { clipboard: false, drive: false });
    paste(screen.getByTestId("desktop"), "pasted");
    expect(clients[0].clipboardStreams).toHaveLength(0);
  });

  it("writes what the desktop copies to the browser's clipboard when the browser allows it", async () => {
    const clipboard = stubBrowserClipboard("granted");
    renderPane();
    await connect();
    await act(async () => {});
    act(() => clients[0].remoteClipboard("copied"));
    await waitFor(() => expect(clipboard.writeText).toHaveBeenCalledWith("copied"));
  });

  it("leaves the browser's clipboard alone when the browser denies it", async () => {
    const clipboard = stubBrowserClipboard("denied");
    renderPane();
    await connect();
    await act(async () => {});
    act(() => clients[0].remoteClipboard("copied"));
    await act(async () => {});
    expect(clipboard.writeText).not.toHaveBeenCalled();
  });
});
