import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory, type StubGuacClient } from "@/__tests__/helpers/stub-guacamole";
import { DesktopWatchPane } from "@/components/audit/desktop-watch-pane";
import { encodeInstruction } from "@/lib/desktop/protocol";
import {
  DesktopWatchSession,
  DESKTOP_WATCH_TEXTS,
  desktopWatchText,
  type DesktopWatchSessionOptions,
} from "@/lib/desktop/watch";

let clients: StubGuacClient[];
let watches: DesktopWatchSession[];
let observers: (() => void)[];

/** A real DesktopWatchSession on the fake socket and stub clients, kept so the test can see it. */
function createWatch(sessionId: string, options: DesktopWatchSessionOptions): DesktopWatchSession {
  const stub = stubGuacFactory();
  clients = stub.clients;
  const watch = new DesktopWatchSession(sessionId, {
    ...options,
    createGuacClient: stub.factory,
    location: { protocol: "https:", host: "admin.example" },
  });
  watches.push(watch);
  return watch;
}

function socket(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

function frame(opcode: string, ...args: string[]): Uint8Array {
  return Uint8Array.from(encodeInstruction(opcode, ...args), (c) => c.charCodeAt(0));
}

function renderPane({ onSessionEnded = vi.fn(), onEnd = vi.fn() } = {}) {
  const view = render(
    <DesktopWatchPane sessionId="s-live" createWatch={createWatch} onSessionEnded={onSessionEnded} onEnd={onEnd} />,
  );
  return { ...view, onSessionEnded, onEnd };
}

async function watching(options?: Parameters<typeof renderPane>[0]) {
  const view = renderPane(options);
  const ws = socket();
  act(() => {
    ws.open();
    ws.receive({ type: "watching", protocol: "rdp" });
  });
  await screen.findByText("Watching read-only");
  await vi.waitFor(() => expect(clients).toHaveLength(1));
  return { ...view, ws, client: clients[0] };
}

beforeEach(() => {
  installFakeWebSocket();
  clients = [];
  watches = [];
  observers = [];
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
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("DesktopWatchPane", () => {
  it("starts a watch of the desktop and shows it connecting", () => {
    renderPane();

    expect(watches.map((w) => w.sessionId)).toEqual(["s-live"]);
    const ws = socket();
    expect(ws.url).toBe("wss://admin.example/api/ws/desktop/watch");
    act(() => ws.open());
    expect(ws.sent).toEqual([{ type: "watch", session_id: "s-live" }]);
    expect(screen.getByText("Connecting…")).toBeInTheDocument();
  });

  it("shows the read-only screen with its badge, and the frames reach it", async () => {
    const { ws, client } = await watching();

    expect(screen.getByTestId("desktop-watch")).toContainElement(client.display.element);
    act(() => ws.receiveBinary(frame("size", "0", "1024", "768")));
    expect(client.instructions).toEqual([["size", "0", "1024", "768"]]);
  });

  it("sends nothing but flow control from the screen", async () => {
    const { ws, client } = await watching();

    client.tunnel.sendMessage("key", 65, 1);
    client.tunnel.sendMessage("sync", 7);

    expect(ws.binary.map((bytes) => String.fromCharCode(...bytes))).toEqual(["4.sync,1.7;"]);
  });

  it("scales the screen to its element when it is resized", async () => {
    const { client } = await watching();
    const box = screen.getByTestId("desktop-watch");
    Object.defineProperty(box, "clientWidth", { value: 512 });
    Object.defineProperty(box, "clientHeight", { value: 600 });

    act(() => observers.forEach((callback) => callback()));

    expect(client.display.scales.at(-1)).toBe(0.5);
  });

  it("asks the page to end the session", async () => {
    const { onEnd } = await watching();

    fireEvent.click(screen.getByRole("button", { name: "End session" }));

    expect(onEnd).toHaveBeenCalledTimes(1);
  });

  it("shows the session's end and tells the page, without the End session button", async () => {
    const { ws, onSessionEnded } = await watching();

    act(() => ws.receive({ type: "ended", reason: "terminated" }));

    expect(await screen.findByText("An Owner ended this session.")).toBeInTheDocument();
    expect(screen.queryByText("Watching read-only")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "End session" })).not.toBeInTheDocument();
    expect(onSessionEnded).toHaveBeenCalledTimes(1);
  });

  it.each(["too_slow", "desktop_error", "client_failed", "disconnected"])(
    "shows a watch that ended with %s without telling the page the session ended",
    async (reason) => {
      const { ws, onSessionEnded } = await watching();

      act(() => ws.receive({ type: "ended", reason }));

      expect(await screen.findByText(desktopWatchText(reason))).toBeInTheDocument();
      expect(onSessionEnded).not.toHaveBeenCalled();
    },
  );

  it("keeps the End session button when guacd dropped only the watch, and has the page read the session again", async () => {
    const { ws, onSessionEnded } = await watching();

    act(() => ws.receive({ type: "ended", reason: "connection_lost" }));

    expect(await screen.findByText(desktopWatchText("connection_lost"))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "End session" })).toBeInTheDocument();
    // The desktop may have ended with the same reason: the page learns which from the session.
    expect(onSessionEnded).toHaveBeenCalledTimes(1);
  });

  it("shows a refusal", async () => {
    const { onSessionEnded } = renderPane();
    const ws = socket();

    act(() => {
      ws.open();
      ws.receive({ type: "refused", detail: "too_many_watchers" });
    });

    expect(await screen.findByText(DESKTOP_WATCH_TEXTS.too_many_watchers)).toBeInTheDocument();
    expect(onSessionEnded).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "End session" })).toBeInTheDocument();
  });

  it("tells the page when the session ended before the watch began", async () => {
    const { onSessionEnded } = renderPane();
    const ws = socket();

    act(() => {
      ws.open();
      ws.receive({ type: "refused", detail: "not_live" });
    });

    expect(await screen.findByText(DESKTOP_WATCH_TEXTS.not_live)).toBeInTheDocument();
    expect(onSessionEnded).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "End session" })).not.toBeInTheDocument();
  });

  it("closes the socket and the client on unmount", async () => {
    const { ws, client, unmount } = await watching();

    unmount();

    expect(ws.closedByClient).toBe(true);
    expect(client.disconnected).toBe(true);
  });
});
