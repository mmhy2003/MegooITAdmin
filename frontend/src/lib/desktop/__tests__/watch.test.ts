import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory, type StubGuacClient } from "@/__tests__/helpers/stub-guacamole";
import { encodeInstruction } from "@/lib/desktop/protocol";
import type { GuacClientFactory } from "@/lib/desktop/session";
import { DESKTOP_WATCH_TEXTS, DesktopWatchSession, desktopWatchText } from "@/lib/desktop/watch";
import { WATCH_TEXTS } from "@/lib/terminal/watch";

const LOCATION = { protocol: "https:", host: "admin.example" };

let clients: StubGuacClient[];
let onChange: ReturnType<typeof vi.fn<() => void>>;
let session: DesktopWatchSession;

function make(factory?: GuacClientFactory): DesktopWatchSession {
  const stub = stubGuacFactory();
  clients = stub.clients;
  session = new DesktopWatchSession("r1", { createGuacClient: factory ?? stub.factory, onChange, location: LOCATION });
  return session;
}

function socket(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

/** Instructions as one binary frame, in bytes of this realm. */
function frame(...instructions: string[][]): Uint8Array {
  const text = instructions.map(([opcode, ...args]) => encodeInstruction(opcode, ...args)).join("");
  return Uint8Array.from(text, (c) => c.charCodeAt(0));
}

/** A binary frame the browser sent, as text. */
function text(bytes: Uint8Array): string {
  return String.fromCharCode(...bytes);
}

/** Let the client factory settle. */
async function settle(): Promise<void> {
  for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 0));
}

/** A watch past `watching`, its client made, attached to a fresh element. */
async function watching(): Promise<{ s: DesktopWatchSession; ws: FakeWebSocket; client: StubGuacClient }> {
  const s = make();
  s.start();
  const ws = socket();
  ws.open();
  ws.receive({ type: "watching", protocol: "rdp" });
  s.attach(document.createElement("div"));
  await settle();
  return { s, ws, client: clients[0] };
}

beforeEach(() => {
  installFakeWebSocket();
  onChange = vi.fn<() => void>();
});

afterEach(() => {
  session?.dispose();
  vi.unstubAllGlobals();
});

describe("DesktopWatchSession.start", () => {
  it("opens the desktop watch socket and sends the watch message once it is open", () => {
    const s = make();
    s.start();
    const ws = socket();
    expect(ws.url).toBe("wss://admin.example/api/ws/desktop/watch");
    expect(ws.binaryType).toBe("arraybuffer");
    expect(ws.sent).toEqual([]);
    ws.open();
    expect(ws.sent).toEqual([{ type: "watch", session_id: "r1" }]);
    expect(s.snapshot()).toEqual({ state: "connecting", detail: null });
  });

  it("is refused with the backend's detail, and makes no client", async () => {
    const s = make();
    s.start();
    socket().open();
    socket().receive({ type: "refused", detail: "not_a_desktop" });
    await settle();
    expect(s.snapshot()).toEqual({ state: "refused", detail: "not_a_desktop" });
    expect(onChange).toHaveBeenCalled();
    expect(clients).toEqual([]);
  });

  it.each([
    [4401, "signed_out"],
    [1006, "unreachable"],
  ])("is refused when the socket closes with %i before watching", (code, detail) => {
    const s = make();
    s.start();
    socket().drop(code);
    expect(s.snapshot()).toEqual({ state: "refused", detail });
  });
});

describe("DesktopWatchSession watching", () => {
  it("is watching and makes a connected client on watching", async () => {
    const { s, client } = await watching();
    expect(s.snapshot()).toEqual({ state: "watching", detail: null });
    expect(clients).toHaveLength(1);
    expect(client.connected).toBe(1);
  });

  it("gives the client the frames, those before it was made too", async () => {
    const s = make();
    s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "watching", protocol: "vnc" });
    ws.receiveBinary(frame(["size", "0", "1024", "768"]));
    await settle();
    ws.receiveBinary(frame(["sync", "42"], ["png", "1", "0", "0", "0", "AAAA"]));
    expect(clients[0].instructions).toEqual([
      ["size", "0", "1024", "768"],
      ["sync", "42"],
      ["png", "1", "0", "0", "0", "AAAA"],
    ]);
  });

  it("sends nothing but flow control, whatever the client tries", async () => {
    const { ws, client } = await watching();
    client.tunnel.sendMessage("key", 65, 1);
    client.tunnel.sendMessage("mouse", 10, 10, 1);
    client.tunnel.sendMessage("size", 800, 600);
    client.tunnel.sendMessage("clipboard", 1, "text/plain");
    client.tunnel.sendMessage("sync", 42);
    client.tunnel.sendMessage("ack", 1, "OK", 0);
    client.tunnel.sendMessage("nop");
    expect(ws.binary.map(text)).toEqual(["4.sync,2.42;", "3.ack,1.1,2.OK,1.0;", "3.nop;"]);
    expect(ws.sent).toEqual([{ type: "watch", session_id: "r1" }]);
  });

  it("shows the display in the attached element and scales it to fit, never above its own size", async () => {
    const { s, client } = await watching();
    const el = document.createElement("div");
    s.attach(el);
    expect(el).toContainElement(client.display.element);
    s.fit(512, 600);
    expect(client.display.scales.at(-1)).toBe(0.5);
    s.fit(4000, 3000);
    expect(client.display.scales.at(-1)).toBe(1);
    client.display.resizeTo(2048, 768);
    expect(client.display.scales.at(-1)).toBe(1);
    s.fit(1024, 3000);
    expect(client.display.scales.at(-1)).toBe(0.5);
  });

  it("is ended with the reason on ended, and the client disconnects", async () => {
    const { s, ws, client } = await watching();
    ws.receive({ type: "ended", reason: "terminated" });
    expect(s.snapshot()).toEqual({ state: "ended", detail: "terminated" });
    expect(client.disconnected).toBe(true);
  });

  it.each([
    [4401, "signed_out"],
    [1000, "disconnected"],
  ])("is ended when the socket closes with %i while watching", async (code, detail) => {
    const { s, ws } = await watching();
    ws.drop(code);
    expect(s.snapshot()).toEqual({ state: "ended", detail });
  });

  it("ends with client_failed and closes the socket when the client cannot be made", async () => {
    const s = make(async () => {
      throw new Error("chunk gone");
    });
    s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "watching", protocol: "rdp" });
    await settle();
    expect(s.snapshot()).toEqual({ state: "ended", detail: "client_failed" });
    expect(ws.closedByClient).toBe(true);
  });

  it("closes the socket and the client on dispose, and tells nothing after", async () => {
    const { s, ws, client } = await watching();
    onChange.mockClear();
    s.dispose();
    expect(ws.closedByClient).toBe(true);
    expect(client.disconnected).toBe(true);
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe("desktopWatchText", () => {
  it("has the terminal watch's texts and the desktop's own", () => {
    expect(DESKTOP_WATCH_TEXTS).toMatchObject(WATCH_TEXTS);
    expect(desktopWatchText("too_many_watchers")).toBe(WATCH_TEXTS.too_many_watchers);
    expect(desktopWatchText("not_a_desktop")).toBe("This session is a terminal, not a desktop.");
    expect(desktopWatchText("desktop_error")).toBe("The watch could not join the desktop.");
  });

  it("falls back to the desktop's end reasons", () => {
    expect(desktopWatchText("terminated")).toBe("An Owner ended this session.");
    expect(desktopWatchText("something_new")).toBe("The session ended.");
  });
});
