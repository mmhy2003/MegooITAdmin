import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { TerminalPane } from "@/components/terminal/terminal-pane";
import { TerminalProvider, useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { stubFactory, type StubTerminal } from "@/lib/terminal/__tests__/stub-terminal";
import { listFolder } from "@/lib/terminal/files";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/terminal/files", async (orig) => ({
  ...(await orig<typeof import("@/lib/terminal/files")>()),
  listFolder: vi.fn(),
}));

let store: TerminalStore;
let terminals: StubTerminal[];

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

/** The pane of the active terminal, as the Sessions page shows it. */
function ActivePane({ focused }: { focused: boolean }) {
  const { sessions, activeId } = useTerminals();
  const active = sessions.find((s) => s.id === activeId);
  return active?.kind === "terminal" ? <TerminalPane key={active.id} snapshot={active} focused={focused} /> : null;
}

type Layout = { focused?: boolean; shown?: boolean };

/** Render the pane, focused or not, or no pane at all; `layout` re-renders it so. */
function renderPane(initial: Layout = {}) {
  const stub = stubFactory();
  terminals = stub.terminals;
  const tree = ({ focused = true, shown = true }: Layout) => (
    <TerminalProvider createTerminal={stub.factory}>
      <Grab />
      {shown && <ActivePane focused={focused} />}
    </TerminalProvider>
  );
  const view = render(tree(initial));
  return { ...view, layout: (next: Layout) => view.rerender(tree(next)) };
}

/** Open a terminal on web-1 that the socket accepts and opens. */
async function connect(fileTransfer = false): Promise<FakeWebSocket> {
  let result!: Promise<unknown>;
  act(() => {
    result = store.open({ serverId: "id-web-1", serverName: "web-1", account: "ops", reason: null });
  });
  const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({ type: "opened", session_id: "r-1", idle_seconds: 900, file_transfer: fileTransfer });
  });
  return ws;
}

beforeEach(() => {
  installFakeWebSocket();
  vi.mocked(listFolder).mockReset();
  const home = { path: "/home/ops", parent: "/home", entries: [], truncated: false, max_bytes: 1 };
  vi.mocked(listFolder).mockResolvedValue(home);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("TerminalPane", () => {
  // The terminal is made on its first attach, so these show its pane again once it exists.
  it("takes the keyboard when its pane is focused", async () => {
    const { layout } = renderPane();
    await connect();
    layout({ shown: false });
    const before = terminals[0].focused;
    layout({ focused: true });
    expect(terminals[0].focused).toBeGreaterThan(before);
  });

  it("does not take the keyboard when its pane is not focused", async () => {
    const { layout } = renderPane();
    await connect();
    layout({ shown: false });
    const before = terminals[0].focused;
    layout({ focused: false });
    expect(terminals[0].focused).toBe(before);
  });

  it("takes the keyboard when its pane becomes focused", async () => {
    const { layout } = renderPane({ focused: false });
    await connect();
    const before = terminals[0].focused;
    layout({ focused: true });
    expect(terminals[0].focused).toBeGreaterThan(before);
  });

  it("says in the info bar that a connected terminal is recorded", async () => {
    renderPane();
    await connect();
    expect(within(screen.getByRole("region", { name: "Session" })).getByText("Recorded")).toBeInTheDocument();
  });

  it("says while an Owner watches, and stops saying it when they leave", async () => {
    renderPane();
    const ws = await connect();
    expect(screen.queryByText("An Owner is watching this session.")).not.toBeInTheDocument();

    act(() => ws.receive({ type: "watchers", count: 1 }));
    expect(screen.getByRole("status")).toHaveTextContent("An Owner is watching this session.");

    act(() => ws.receive({ type: "watchers", count: 0 }));
    expect(screen.queryByText("An Owner is watching this session.")).not.toBeInTheDocument();
  });

  it("says an Owner ended the session, with their note", async () => {
    renderPane();
    const ws = await connect();
    act(() =>
      ws.receive({ type: "ended", reason: "terminated", exit_status: null, duration_seconds: 7, note: "Maintenance" }),
    );

    const overlay = screen.getByRole("alertdialog", { name: "Session ended" });
    expect(within(overlay).getByText("An Owner ended this session.")).toBeInTheDocument();
    expect(within(overlay).getByText("Note: Maintenance")).toBeInTheDocument();
  });

  it("shows no note when an Owner ended the session without one", async () => {
    renderPane();
    const ws = await connect();
    act(() => ws.receive({ type: "ended", reason: "terminated", exit_status: null, duration_seconds: 7 }));

    const overlay = screen.getByRole("alertdialog", { name: "Session ended" });
    expect(within(overlay).getByText("An Owner ended this session.")).toBeInTheDocument();
    expect(within(overlay).queryByText(/^Note:/)).not.toBeInTheDocument();
  });

  it("has no Files button when the group does not allow file transfer", async () => {
    renderPane();
    await connect(false);
    expect(screen.queryByRole("button", { name: "Files" })).not.toBeInTheDocument();
  });

  it("opens the Files panel beside the terminal, and closes it", async () => {
    renderPane();
    await connect(true);
    const fit = vi.spyOn(store.terminal(store.snapshot().activeId as string)!, "fit");
    const button = within(screen.getByRole("region", { name: "Session" })).getByRole("button", { name: "Files" });
    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("region", { name: "Files" })).not.toBeInTheDocument();

    await userEvent.click(button);
    expect(button).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByRole("region", { name: "Files" })).toBeInTheDocument();
    expect(await screen.findByText("This folder is empty.")).toBeInTheDocument();
    expect(fit).toHaveBeenCalled();

    fit.mockClear();
    await userEvent.click(button);
    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("region", { name: "Files" })).not.toBeInTheDocument();
    expect(fit).toHaveBeenCalled();
  });

  it("offers Send to assistant in the info bar, disabled while nothing is selected", async () => {
    renderPane();
    await connect();
    const bar = screen.getByRole("region", { name: "Session" });
    expect(within(bar).getByRole("button", { name: "Send to assistant" })).toBeDisabled();
  });

  it("sends the selected text to a new chat tab as terminal evidence", async () => {
    renderPane();
    await connect();
    await act(async () => {});
    act(() => terminals[0].select("df -h\n/dev/sda1  20G"));
    const button = screen.getByRole("button", { name: "Send to assistant" });
    expect(button).toBeEnabled();

    await userEvent.setup().click(button);

    const chat = store.chatTabs()[0];
    expect(chat.chat.snapshot().draft.evidence).toEqual([
      {
        id: "e1",
        kind: "terminal",
        remoteSessionId: "r-1",
        alertId: null,
        serverId: "id-web-1",
        serverName: "web-1",
        label: "Terminal as ops",
        text: "df -h\n/dev/sda1  20G",
        lines: 2,
      },
    ]);
  });
});
