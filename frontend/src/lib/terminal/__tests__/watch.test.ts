import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { WatchSession, WATCH_TEXTS, watchText } from "@/lib/terminal/watch";
import type { ViewTerminalFactory } from "@/lib/terminal/xterm";
import { StubViewTerminal } from "@/lib/terminal/__tests__/stub-terminal";

const LOCATION = { protocol: "https:", host: "admin.example" };

let terminals: StubViewTerminal[];
let disposed: StubViewTerminal[];
let onChange: ReturnType<typeof vi.fn<() => void>>;
let session: WatchSession;

function make(): WatchSession {
  const factory: ViewTerminalFactory = async () => {
    const terminal = new StubViewTerminal();
    terminals.push(terminal);
    return { terminal, dispose: () => void disposed.push(terminal) };
  };
  session = new WatchSession("r1", { createTerminal: factory, onChange, location: LOCATION });
  return session;
}

function socket(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

/** `text` as bytes of this realm: jsdom's TextEncoder gives a Uint8Array that `instanceof` does not know. */
function ascii(text: string): Uint8Array {
  return Uint8Array.from(text, (c) => c.charCodeAt(0));
}

/** Let the terminal factory's promise settle. */
async function settle(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

/** A session past `watching` at 120×40, attached to a fresh element. */
async function watching(): Promise<{ s: WatchSession; ws: FakeWebSocket; term: StubViewTerminal }> {
  const s = make();
  s.start();
  const ws = socket();
  ws.open();
  ws.receive({ type: "watching", cols: 120, rows: 40 });
  s.attach(document.createElement("div"));
  await settle();
  return { s, ws, term: terminals[0] };
}

beforeEach(() => {
  installFakeWebSocket();
  terminals = [];
  disposed = [];
  onChange = vi.fn<() => void>();
});

afterEach(() => {
  session?.dispose();
  vi.unstubAllGlobals();
});

describe("WatchSession.start", () => {
  it("opens the watch socket and sends the watch message once it is open", () => {
    const s = make();
    s.start();
    const ws = socket();
    expect(ws.url).toBe("wss://admin.example/api/ws/terminal/watch");
    expect(ws.binaryType).toBe("arraybuffer");
    expect(ws.sent).toEqual([]);
    ws.open();
    expect(ws.sent).toEqual([{ type: "watch", session_id: "r1" }]);
    expect(s.snapshot()).toEqual({ state: "connecting", detail: null, cols: null, rows: null });
  });

  it("uses ws: on a page served over http", () => {
    session = new WatchSession("r1", {
      createTerminal: async () => ({ terminal: new StubViewTerminal(), dispose: () => {} }),
      onChange,
      location: { protocol: "http:", host: "localhost:3000" },
    });
    session.start();
    expect(socket().url).toBe("ws://localhost:3000/api/ws/terminal/watch");
  });
});

describe("WatchSession messages", () => {
  it("watching stores the size and resizes the terminal once attached", async () => {
    const s = make();
    s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "watching", cols: 120, rows: 40 });
    expect(s.snapshot()).toEqual({ state: "watching", detail: null, cols: 120, rows: 40 });
    expect(onChange).toHaveBeenCalled();
    const el = document.createElement("div");
    s.attach(el);
    await settle();
    const term = terminals[0];
    expect(term.opened).toHaveLength(1);
    expect(el.contains(term.opened[0])).toBe(true);
    expect(term.resizes).toEqual([[120, 40]]);
  });

  it("writes output, holding what comes before attach until the terminal is made", async () => {
    const s = make();
    s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "watching", cols: 80, rows: 24 });
    ws.receiveBinary(ascii("tail "));
    s.attach(document.createElement("div"));
    await settle();
    const term = terminals[0];
    expect(term.text()).toBe("tail ");
    ws.receiveBinary(ascii("live"));
    expect(term.text()).toBe("tail live");
  });

  it("a resize message resizes the terminal", async () => {
    const { s, ws, term } = await watching();
    ws.receive({ type: "resize", cols: 100, rows: 30 });
    expect(term.resizes).toEqual([
      [120, 40],
      [100, 30],
    ]);
    expect(s.snapshot()).toMatchObject({ cols: 100, rows: 30 });
  });

  it("ended moves the state to ended with its reason", async () => {
    const { s, ws } = await watching();
    ws.receive({ type: "ended", reason: "too_slow" });
    ws.drop(1000);
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "too_slow" });
  });

  it("refused moves the state to refused with its detail", () => {
    const s = make();
    s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "refused", detail: "forbidden" });
    ws.drop(1000);
    expect(s.snapshot()).toEqual({ state: "refused", detail: "forbidden", cols: null, rows: null });
  });

  it("ignores frames it does not know", async () => {
    const { s, ws, term } = await watching();
    ws.receive({ type: "watchers", count: 2 });
    ws.receive("not json");
    ws.receive({ type: "resize", cols: "wide" });
    expect(s.snapshot()).toEqual({ state: "watching", detail: null, cols: 120, rows: 40 });
    expect(term.resizes).toEqual([[120, 40]]);
  });

  it("never sends anything after the watch message", async () => {
    const { s, ws } = await watching();
    ws.receiveBinary(ascii("x"));
    ws.receive({ type: "resize", cols: 100, rows: 30 });
    s.attach(document.createElement("div"));
    ws.receive({ type: "ended", reason: "exited" });
    expect(ws.sent).toEqual([{ type: "watch", session_id: "r1" }]);
    expect(ws.binary).toEqual([]);
  });
});

describe("WatchSession close", () => {
  it("a 4401 close while watching ends it as signed out", async () => {
    const { s, ws } = await watching();
    ws.drop(4401);
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "signed_out" });
  });

  it("another close while watching ends it as disconnected", async () => {
    const { s, ws } = await watching();
    ws.drop(1006);
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "disconnected" });
  });

  it("a close while connecting refuses it as unreachable", () => {
    const s = make();
    s.start();
    socket().drop(1006);
    expect(s.snapshot()).toMatchObject({ state: "refused", detail: "unreachable" });
  });

  it("a 4401 close while connecting refuses it as signed out", () => {
    const s = make();
    s.start();
    socket().drop(4401);
    expect(s.snapshot()).toMatchObject({ state: "refused", detail: "signed_out" });
  });
});

describe("WatchSession.dispose", () => {
  it("closes the socket and disposes the terminal, and calls onChange no more", async () => {
    const { s, ws, term } = await watching();
    onChange.mockClear();
    s.dispose();
    expect(ws.closedByClient).toBe(true);
    expect(disposed).toEqual([term]);
    expect(term.opened[0].isConnected).toBe(false);
    ws.receive({ type: "ended", reason: "exited" });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("disposes a terminal that is made after dispose", async () => {
    const s = make();
    s.start();
    s.attach(document.createElement("div"));
    s.dispose();
    await settle();
    expect(disposed).toEqual(terminals);
    expect(terminals[0]?.opened ?? []).toEqual([]);
  });
});

describe("watchText", () => {
  it("has a text for each refusal and end of a watch", () => {
    expect(watchText("forbidden")).toBe("Only an Owner can watch a session.");
    expect(watchText("not_live")).toBe("This session has ended. Its recording is below.");
    expect(watchText("too_slow")).toBe("The watch stopped because this browser fell behind.");
    expect(Object.keys(WATCH_TEXTS).sort()).toEqual([
      "forbidden",
      "invalid_message",
      "not_found",
      "not_live",
      "signed_out",
      "too_many_watchers",
      "too_slow",
    ]);
  });

  it("falls back to the session's own end texts", () => {
    expect(watchText("terminated")).toBe("An Owner ended this session.");
    expect(watchText("exited")).toBe("The shell ended.");
    expect(watchText("something_new")).toBe("The session ended.");
  });
});
