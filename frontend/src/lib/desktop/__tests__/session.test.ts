import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory, type StubGuacClient } from "@/__tests__/helpers/stub-guacamole";
import { encodeInstruction, type DesktopProtocol } from "@/lib/desktop/protocol";
import { DesktopSession, type DesktopInfo } from "@/lib/desktop/session";
import { FakeXhr } from "@/lib/terminal/__tests__/fake-xhr";

const INFO: DesktopInfo = {
  serverId: "s1",
  serverName: "win-1",
  protocol: "rdp",
  accountId: "a1",
  accountLabel: "CORP\\ops",
  reason: "patch",
};
const LOCATION = { protocol: "https:", host: "admin.example" };
const SIZE = { width: 1280, height: 720, dpi: 96 };

let clock: number;
let clients: StubGuacClient[];
let onChange: ReturnType<typeof vi.fn<() => void>>;
let session: DesktopSession;

function make(info: DesktopInfo = INFO): DesktopSession {
  const stub = stubGuacFactory();
  clients = stub.clients;
  session = new DesktopSession("d1", info, {
    createGuacClient: stub.factory,
    onChange,
    location: LOCATION,
    now: () => clock,
  });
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

/** Let the client factory and the library load settle. */
async function settle(): Promise<void> {
  for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 0));
}

function opened(protocol: DesktopProtocol = "rdp", clipboard = true) {
  return { type: "opened", session_id: "r1", protocol, idle_seconds: 900, clipboard, drive: false };
}

/** A session past `opened`, its client made, attached to a fresh element. */
async function connected(
  protocol: DesktopProtocol = "rdp",
  clipboard = true,
): Promise<{ s: DesktopSession; ws: FakeWebSocket; client: StubGuacClient; el: HTMLElement }> {
  const s = make({ ...INFO, protocol });
  const started = s.start(SIZE);
  const ws = socket();
  ws.open();
  ws.receive({ type: "accepted" });
  await started;
  ws.receive(opened(protocol, clipboard));
  await settle();
  const el = document.createElement("div");
  document.body.appendChild(el);
  s.attach(el);
  return { s, ws, client: clients[0], el };
}

beforeEach(() => {
  installFakeWebSocket();
  clock = 1_000_000;
  onChange = vi.fn<() => void>();
});

afterEach(() => {
  session?.dispose();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("DesktopSession.start", () => {
  it("opens the desktop socket and sends the open message with the account and the size", async () => {
    const s = make();
    const started = s.start(SIZE);
    const ws = socket();
    expect(ws.url).toBe("wss://admin.example/api/ws/desktop");
    expect(ws.binaryType).toBe("arraybuffer");
    expect(ws.sent).toEqual([]);
    ws.open();
    expect(ws.sent).toEqual([
      { type: "open", server_id: "s1", account_id: "a1", reason: "patch", width: 1280, height: 720, dpi: 96 },
    ]);
    ws.receive({ type: "accepted" });
    await expect(started).resolves.toEqual({ ok: true });
    expect(s.snapshot()).toMatchObject({ kind: "desktop", id: "d1", state: "connecting", info: INFO });
  });

  it("is connected on opened, with what the backend said, and makes the client", async () => {
    const s = make();
    const started = s.start(SIZE);
    socket().open();
    socket().receive({ type: "accepted" });
    await started;
    expect(clients).toHaveLength(0);
    socket().receive({ type: "opened", session_id: "r1", protocol: "rdp", idle_seconds: 600, clipboard: true, drive: true });
    expect(s.snapshot()).toMatchObject({
      state: "connected",
      sessionId: "r1",
      idleSeconds: 600,
      clipboard: true,
      drive: true,
      openedAt: clock,
      lastInputAt: clock,
    });
    expect(onChange).toHaveBeenCalled();
    await settle();
    expect(clients).toHaveLength(1);
    expect(clients[0].connected).toBe(1);
  });

  it("resolves with the detail and keeps it shown when refused", async () => {
    const s = make();
    const started = s.start(SIZE);
    socket().open();
    socket().receive({ type: "refused", detail: "host_key_not_pinned" });
    await expect(started).resolves.toEqual({ ok: false, detail: "host_key_not_pinned" });
    expect(s.snapshot()).toMatchObject({ state: "refused", detail: "host_key_not_pinned" });
    expect(socket().closedByClient).toBe(true);
  });

  it("is failed when the connection fails after accepted", async () => {
    const s = make();
    const started = s.start(SIZE);
    socket().open();
    socket().receive({ type: "accepted" });
    await started;
    socket().receive({ type: "failed", detail: "sign_in_refused" });
    expect(s.snapshot()).toMatchObject({ state: "failed", detail: "sign_in_refused" });
  });

  it("answers signed_out for a 4401 close before the desktop opens, unreachable otherwise", async () => {
    const s = make();
    const started = s.start(SIZE);
    socket().drop(4401);
    await expect(started).resolves.toEqual({ ok: false, detail: "signed_out" });
    expect(s.snapshot()).toMatchObject({ state: "failed", detail: "signed_out" });
    s.dispose();
    const t = make();
    const again = t.start(SIZE);
    socket().drop(1006);
    await expect(again).resolves.toEqual({ ok: false, detail: "unreachable" });
  });
});

describe("DesktopSession client", () => {
  it("fails and closes the socket when the client cannot be made", async () => {
    session = new DesktopSession("d1", INFO, {
      createGuacClient: () => Promise.reject(new Error("chunk failed to load")),
      onChange,
      location: LOCATION,
      now: () => clock,
    });
    const started = session.start(SIZE);
    const ws = socket();
    ws.open();
    ws.receive({ type: "accepted" });
    await started;
    ws.receive(opened());
    ws.receiveBinary(frame(["sync", "1"]));
    await settle();
    expect(session.snapshot()).toMatchObject({ state: "failed", detail: "client_failed" });
    expect(ws.closedByClient).toBe(true);
  });

  it("disconnects a client made after the desktop ended", async () => {
    const s = make();
    const started = s.start(SIZE);
    socket().open();
    socket().receive({ type: "accepted" });
    await started;
    socket().receive(opened());
    socket().receive({ type: "ended", reason: "terminated", duration_seconds: 1, note: null });
    await settle();
    expect(clients[0].disconnected).toBe(true);
  });
});

describe("DesktopSession instructions", () => {
  it("gives the client's tunnel every instruction in order, also those that came before the client", async () => {
    const s = make();
    const started = s.start(SIZE);
    const ws = socket();
    ws.open();
    ws.receive({ type: "accepted" });
    await started;
    ws.receiveBinary(frame(["size", "0", "1024", "768"]));
    ws.receive(opened());
    // Half an instruction before the client exists, the rest after.
    const rest = frame(["rect", "0", "1", "1", "10", "10"], ["sync", "1000"]);
    ws.receiveBinary(rest.slice(0, 7));
    await settle();
    ws.receiveBinary(rest.slice(7));
    expect(clients[0].instructions).toEqual([
      ["size", "0", "1024", "768"],
      ["rect", "0", "1", "1", "10", "10"],
      ["sync", "1000"],
    ]);
  });

  it("sends what the client sends through the tunnel as binary frames", async () => {
    const { ws, client } = await connected();
    client.tunnel.sendMessage("sync", 1000);
    expect(new TextDecoder().decode(ws.binary[0])).toBe("4.sync,4.1000;");
  });
});

describe("DesktopSession states", () => {
  it("counts watchers, moves the clock on active, and ends with the reason and duration", async () => {
    const { s, ws } = await connected();
    ws.receive({ type: "watchers", count: 2 });
    expect(s.snapshot().watchers).toBe(2);
    clock += 5000;
    ws.receive({ type: "active" });
    expect(s.snapshot().lastInputAt).toBe(clock);
    ws.receive({ type: "ended", reason: "terminated", duration_seconds: 42, note: "maintenance" });
    expect(s.snapshot()).toMatchObject({
      state: "ended",
      detail: "terminated",
      durationSeconds: 42,
      endNote: "maintenance",
    });
  });

  it("ends as disconnected when the socket drops, and signed_out for 4401", async () => {
    const { s, ws } = await connected();
    ws.drop(1006);
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "disconnected" });
    s.dispose();
    const second = await connected();
    second.ws.drop(4401);
    expect(second.s.snapshot()).toMatchObject({ state: "ended", detail: "signed_out" });
  });

  it("releases held keys and stops the pointer and keys once ended, keeping the display", async () => {
    const { s, ws, client, el } = await connected();
    s.focus();
    const target = el.firstElementChild as HTMLElement;
    target.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
    ws.receive({ type: "ended", reason: "idle", duration_seconds: 900, note: null });
    expect(client.keys).toEqual([
      [1, 0xff0d],
      [0, 0xff0d],
    ]);
    expect(client.disconnected).toBe(true);
    expect(el.contains(client.display.element)).toBe(true);
    const seen = client.mouse.length;
    client.display.element.dispatchEvent(new MouseEvent("mousemove", { clientX: 7, clientY: 8, bubbles: true }));
    target.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", code: "Tab", keyCode: 9, bubbles: true }));
    s.sendCtrlAltDel();
    expect(client.mouse).toHaveLength(seen);
    expect(client.keys).toHaveLength(2);
  });

  it("stops the client when the socket drops", async () => {
    const { ws, client } = await connected();
    ws.drop(1006);
    expect(client.disconnected).toBe(true);
  });

  it("keeps an ended state when the socket closes after it", async () => {
    const { s, ws } = await connected();
    ws.receive({ type: "ended", reason: "idle", duration_seconds: 900, note: null });
    ws.drop(1000);
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "idle" });
  });
});

describe("DesktopSession attach and input", () => {
  it("shows the client's display in the element, and takes it out on detach", async () => {
    const { s, client, el } = await connected();
    expect(el.contains(client.display.element)).toBe(true);
    s.detach();
    expect(el.contains(client.display.element)).toBe(false);
  });

  it("sends the pointer while attached, and each move counts as input", async () => {
    const { s, client } = await connected();
    clock += 3000;
    client.display.element.dispatchEvent(new MouseEvent("mousemove", { clientX: 5, clientY: 6, bubbles: true }));
    expect(client.mouse.length).toBeGreaterThan(0);
    expect(s.snapshot().lastInputAt).toBe(clock);
    s.detach();
    const seen = client.mouse.length;
    client.display.element.dispatchEvent(new MouseEvent("mousemove", { clientX: 7, clientY: 8, bubbles: true }));
    expect(client.mouse).toHaveLength(seen);
  });

  it("sends keys typed in the focused desktop, and none once detached", async () => {
    const { s, client, el } = await connected();
    s.focus();
    const target = el.firstElementChild as HTMLElement;
    expect(document.activeElement).toBe(target);
    clock += 2000;
    target.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
    target.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
    expect(client.keys).toEqual([
      [1, 0xff0d],
      [0, 0xff0d],
    ]);
    expect(s.snapshot().lastInputAt).toBe(clock);
    s.detach();
    target.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
    expect(client.keys).toHaveLength(2);
  });

  it("sends Ctrl+Alt+Del as three keys down, then up", async () => {
    const { s, client } = await connected();
    s.sendCtrlAltDel();
    expect(client.keys).toEqual([
      [1, 0xffe3],
      [1, 0xffe9],
      [1, 0xffff],
      [0, 0xffff],
      [0, 0xffe9],
      [0, 0xffe3],
    ]);
  });
});

describe("DesktopSession.fit", () => {
  it("sends the RDP desktop the pane's size once it stops changing", async () => {
    const { s, client } = await connected("rdp");
    vi.useFakeTimers();
    s.fit(800, 600);
    s.fit(900, 700);
    vi.advanceTimersByTime(249);
    expect(client.sizes).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(client.sizes).toEqual([[900, 700]]);
    expect(s.size()).toEqual({ width: 900, height: 700, dpi: 96 });
  });

  it("scales a VNC screen to fit, never above its own size", async () => {
    const { s, client } = await connected("vnc");
    s.fit(512, 600);
    expect(client.display.scales.at(-1)).toBe(0.5);
    s.fit(2048, 1536);
    expect(client.display.scales.at(-1)).toBe(1);
    client.display.resizeTo(800, 600);
    expect(client.display.scales.at(-1)).toBe(1);
    s.fit(400, 600);
    expect(client.display.scales.at(-1)).toBe(0.5);
    vi.useFakeTimers();
    vi.advanceTimersByTime(1000);
    expect(client.sizes).toEqual([]);
  });
});

describe("DesktopSession clipboard", () => {
  it("sends text to the remote clipboard when the group allows it", async () => {
    const { s, client } = await connected("rdp", true);
    s.sendClipboard("héllo");
    expect(client.clipboardStreams).toHaveLength(1);
    expect(client.clipboardStreams[0]).toMatchObject({ mimetype: "text/plain", ended: true });
    expect(client.clipboardStreams[0].text()).toBe("héllo");
  });

  it("sends nothing when the clipboard is off", async () => {
    const { s, client } = await connected("rdp", false);
    s.sendClipboard("secret");
    expect(client.clipboardStreams).toEqual([]);
  });

  /** Press Ctrl, then V, in the focused desktop; whether the browser may still paste. */
  function pressCtrlV(s: DesktopSession, el: HTMLElement): boolean {
    s.focus();
    const target = el.firstElementChild as HTMLElement;
    target.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Control", code: "ControlLeft", keyCode: 17, ctrlKey: true, bubbles: true }),
    );
    return target.dispatchEvent(
      new KeyboardEvent("keydown", { key: "v", code: "KeyV", keyCode: 86, ctrlKey: true, bubbles: true, cancelable: true }),
    );
  }

  function releaseV(el: HTMLElement): void {
    const target = el.firstElementChild as HTMLElement;
    target.dispatchEvent(new KeyboardEvent("keyup", { key: "v", code: "KeyV", keyCode: 86, ctrlKey: true, bubbles: true }));
  }

  it("lets Ctrl+V reach the browser's paste, and sends the V once the pasted text is on the remote clipboard", async () => {
    const { s, client, el } = await connected("rdp", true);
    expect(pressCtrlV(s, el)).toBe(true);
    expect(client.keys).toEqual([[1, 0xffe3]]);
    s.sendClipboard("new text");
    expect(client.clipboardStreams[0].text()).toBe("new text");
    expect(client.keys).toEqual([
      [1, 0xffe3],
      [1, 0x76],
      [0, 0x76],
    ]);
    releaseV(el);
    expect(client.keys).toHaveLength(3);
  });

  it("sends the V when Ctrl+V pasted no text, so the remote clipboard is pasted", async () => {
    const { s, client, el } = await connected("rdp", true);
    pressCtrlV(s, el);
    releaseV(el);
    expect(client.clipboardStreams).toEqual([]);
    expect(client.keys).toEqual([
      [1, 0xffe3],
      [1, 0x76],
      [0, 0x76],
    ]);
  });

  it("keeps Ctrl+V from the browser when the clipboard is off", async () => {
    const { s, client, el } = await connected("rdp", false);
    expect(pressCtrlV(s, el)).toBe(false);
    expect(client.keys).toEqual([
      [1, 0xffe3],
      [1, 0x76],
    ]);
  });

  it("keeps the remote clipboard's text", async () => {
    const { s, client } = await connected();
    client.remoteClipboard("from windows ✓");
    expect(s.snapshot().remoteClipboard).toBe("from windows ✓");
  });
});

describe("DesktopSession.dispose", () => {
  it("closes the socket and the client, and calls onChange no more", async () => {
    const { s, ws, client, el } = await connected();
    s.dispose();
    expect(ws.closedByClient).toBe(true);
    expect(client.disconnected).toBe(true);
    expect(el.children).toHaveLength(0);
    onChange.mockClear();
    ws.receive({ type: "watchers", count: 1 });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("disconnects a client that is made after dispose", async () => {
    const s = make();
    const started = s.start(SIZE);
    socket().open();
    socket().receive({ type: "accepted" });
    await started;
    socket().receive(opened());
    s.dispose();
    await settle();
    expect(clients[0].disconnected).toBe(true);
  });
});

describe("DesktopSession transfers", () => {
  it("uploads to the session's shared drive, and each upload counts as activity", async () => {
    FakeXhr.reset();
    vi.stubGlobal("XMLHttpRequest", FakeXhr);
    const { s } = await connected();
    clock += 5_000;
    void s.transfers.upload(new File(["hi"], "a.txt"), "/", false);
    expect(FakeXhr.made[0].url).toBe("/api/remote-sessions/r1/drive/content?path=%2Fa.txt&replace=false");
    FakeXhr.made[0].progress(1, 2);
    expect(s.snapshot().lastInputAt).toBe(clock);
  });
});
