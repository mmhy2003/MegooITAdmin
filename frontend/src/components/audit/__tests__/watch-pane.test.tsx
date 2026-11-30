import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { WatchPane } from "@/components/audit/watch-pane";
import { StubViewTerminal } from "@/lib/terminal/__tests__/stub-terminal";
import { WATCH_TEXTS, WatchSession, type WatchSessionOptions } from "@/lib/terminal/watch";
import type { ViewTerminalFactory } from "@/lib/terminal/xterm";

let terminals: StubViewTerminal[];
let disposed: StubViewTerminal[];
let watches: WatchSession[];

const factory: ViewTerminalFactory = async () => {
  const terminal = new StubViewTerminal();
  terminals.push(terminal);
  return { terminal, dispose: () => void disposed.push(terminal) };
};

/** A real WatchSession on the fake socket, kept so the test can see it. */
function createWatch(sessionId: string, options: WatchSessionOptions): WatchSession {
  const watch = new WatchSession(sessionId, { ...options, location: { protocol: "https:", host: "admin.example" } });
  watches.push(watch);
  return watch;
}

function socket(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

/** `text` as bytes of this realm. */
function ascii(text: string): Uint8Array {
  return Uint8Array.from(text, (c) => c.charCodeAt(0));
}

function renderPane(onSessionEnded = vi.fn()) {
  const view = render(
    <WatchPane sessionId="s-live" createTerminal={factory} createWatch={createWatch} onSessionEnded={onSessionEnded} />,
  );
  return { ...view, onSessionEnded };
}

async function watching() {
  const view = renderPane();
  const ws = socket();
  act(() => {
    ws.open();
    ws.receive({ type: "watching", cols: 132, rows: 43 });
  });
  await screen.findByText("Watching, read-only");
  return { ...view, ws };
}

beforeEach(() => {
  installFakeWebSocket();
  terminals = [];
  disposed = [];
  watches = [];
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("WatchPane", () => {
  it("starts a watch of the session and shows it connecting", () => {
    renderPane();

    expect(watches.map((w) => w.sessionId)).toEqual(["s-live"]);
    const ws = socket();
    expect(ws.url).toBe("wss://admin.example/api/ws/terminal/watch");
    act(() => ws.open());
    expect(ws.sent).toEqual([{ type: "watch", session_id: "s-live" }]);
    expect(screen.getByText("Connecting…")).toBeInTheDocument();
  });

  it("shows 'Watching, read-only' and writes the output into its terminal at the watched size", async () => {
    const { ws } = await watching();

    act(() => ws.receiveBinary(ascii("$ uptime\r\n")));
    await vi.waitFor(() => expect(terminals[0]?.text()).toBe("$ uptime\r\n"));
    const terminal = terminals[0];
    expect(terminal.resizes).toContainEqual([132, 43]);
    const el = terminal.opened[0];
    expect(screen.getByTestId("terminal")).toContainElement(el);
    expect(screen.getByTestId("terminal").parentElement).toHaveClass("overflow-auto");
  });

  it("shows the session's end and tells the page", async () => {
    const { ws, onSessionEnded } = await watching();

    act(() => ws.receive({ type: "ended", reason: "terminated" }));

    expect(await screen.findByText("An Owner ended this session.")).toBeInTheDocument();
    expect(screen.queryByText("Watching, read-only")).not.toBeInTheDocument();
    expect(onSessionEnded).toHaveBeenCalledTimes(1);
  });

  it("shows a watch that fell behind without telling the page the session ended", async () => {
    const { ws, onSessionEnded } = await watching();

    act(() => ws.receive({ type: "ended", reason: "too_slow" }));

    expect(await screen.findByText(WATCH_TEXTS.too_slow)).toBeInTheDocument();
    expect(onSessionEnded).not.toHaveBeenCalled();
  });

  it("shows a refusal", async () => {
    const { onSessionEnded } = renderPane();
    const ws = socket();

    act(() => {
      ws.open();
      ws.receive({ type: "refused", detail: "too_many_watchers" });
    });

    expect(await screen.findByText(WATCH_TEXTS.too_many_watchers)).toBeInTheDocument();
    expect(onSessionEnded).not.toHaveBeenCalled();
  });

  it("tells the page when the session ended before the watch began", async () => {
    const { onSessionEnded } = renderPane();
    const ws = socket();

    act(() => {
      ws.open();
      ws.receive({ type: "refused", detail: "not_live" });
    });

    expect(await screen.findByText(WATCH_TEXTS.not_live)).toBeInTheDocument();
    expect(onSessionEnded).toHaveBeenCalledTimes(1);
  });

  it("closes the socket and the terminal on unmount", async () => {
    const { ws, unmount } = await watching();
    await vi.waitFor(() => expect(terminals).toHaveLength(1));

    unmount();

    expect(ws.closedByClient).toBe(true);
    expect(disposed).toEqual(terminals);
  });
});
