import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { TerminalSession, type TerminalInfo } from "@/lib/terminal/session";
import { stubFactory, type StubTerminal } from "@/lib/terminal/__tests__/stub-terminal";
import { FakeXhr } from "@/lib/terminal/__tests__/fake-xhr";

const INFO: TerminalInfo = { serverId: "s1", serverName: "web-1", account: "ops", reason: "deploy" };
const LOCATION = { protocol: "https:", host: "admin.example" };

let clock: number;
let terminals: StubTerminal[];
let onChange: ReturnType<typeof vi.fn<() => void>>;
let session: TerminalSession;

function make(): TerminalSession {
  const stub = stubFactory();
  terminals = stub.terminals;
  session = new TerminalSession("t1", INFO, {
    createTerminal: stub.factory,
    onChange,
    location: LOCATION,
    now: () => clock,
  });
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

/** A session past `opened`, attached to a fresh element. */
async function connected(): Promise<{ s: TerminalSession; ws: FakeWebSocket; term: StubTerminal; el: HTMLElement }> {
  const s = make();
  const started = s.start();
  const ws = socket();
  ws.open();
  ws.receive({ type: "accepted" });
  await started;
  ws.receive({ type: "opened", session_id: "r1", idle_seconds: 900 });
  const el = document.createElement("div");
  s.attach(el);
  await settle();
  return { s, ws, term: terminals[0], el };
}

beforeEach(() => {
  installFakeWebSocket();
  clock = 1_000_000;
  onChange = vi.fn<() => void>();
});

afterEach(() => {
  session?.dispose();
  vi.unstubAllGlobals();
});

describe("TerminalSession.start", () => {
  it("opens the terminal socket and sends the open message at 80×24 once it is open", async () => {
    const s = make();
    const started = s.start();
    const ws = socket();
    expect(ws.url).toBe("wss://admin.example/api/ws/terminal");
    expect(ws.binaryType).toBe("arraybuffer");
    expect(ws.sent).toEqual([]);
    ws.open();
    expect(ws.sent).toEqual([
      { type: "open", server_id: "s1", account: "ops", reason: "deploy", cols: 80, rows: 24 },
    ]);
    ws.receive({ type: "accepted" });
    await expect(started).resolves.toEqual({ ok: true });
    expect(s.snapshot().state).toBe("connecting");
  });

  it("gives the refusal, ends refused and closes the socket", async () => {
    const s = make();
    const started = s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "refused", detail: "reason_required" });
    await expect(started).resolves.toEqual({ ok: false, detail: "reason_required" });
    expect(s.snapshot()).toMatchObject({ state: "refused", detail: "reason_required" });
    expect(ws.readyState).toBe(FakeWebSocket.CLOSED);
  });

  it("gives unreachable when the socket closes first", async () => {
    const s = make();
    const started = s.start();
    socket().drop(1006);
    await expect(started).resolves.toEqual({ ok: false, detail: "unreachable" });
    expect(s.snapshot()).toMatchObject({ state: "failed", detail: "unreachable" });
  });

  it("gives signed_out when the socket closes first with 4401", async () => {
    const s = make();
    const started = s.start();
    socket().drop(4401);
    await expect(started).resolves.toEqual({ ok: false, detail: "signed_out" });
  });

  it("ends failed on a failure after accepted", async () => {
    const s = make();
    const started = s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "accepted" });
    await started;
    ws.receive({ type: "failed", detail: "key_refused" });
    expect(s.snapshot()).toMatchObject({ state: "failed", detail: "key_refused" });
    expect(ws.readyState).toBe(FakeWebSocket.CLOSED);
  });

  it("is connected on opened, with the session id, the idle timeout and the times", async () => {
    const s = make();
    const started = s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "accepted" });
    await started;
    clock = 2_000_000;
    ws.receive({ type: "opened", session_id: "r1", idle_seconds: 900 });
    expect(s.snapshot()).toMatchObject({
      id: "t1",
      info: INFO,
      state: "connected",
      sessionId: "r1",
      idleSeconds: 900,
      openedAt: 2_000_000,
      lastInputAt: 2_000_000,
    });
  });

  it("is a terminal's snapshot, with no watchers, no end note and no file transfer at first", () => {
    const s = make();
    expect(s.snapshot()).toMatchObject({ kind: "terminal", watchers: 0, endNote: null, fileTransfer: false });
  });

  it("knows on opened whether file transfer is on", async () => {
    const s = make();
    const started = s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "accepted" });
    await started;
    ws.receive({ type: "opened", session_id: "r1", idle_seconds: 900, file_transfer: true });
    expect(s.snapshot().fileTransfer).toBe(true);
  });

  it("moves the last input to now on active", async () => {
    const { s, ws } = await connected();
    clock += 5_000;
    ws.receive({ type: "active" });
    expect(s.snapshot().lastInputAt).toBe(clock);
  });

  it("moves the last input to now on touch() while connected, and not otherwise", async () => {
    const fresh = make();
    fresh.touch();
    expect(fresh.snapshot().lastInputAt).toBeNull();
    fresh.dispose();

    const { s, ws } = await connected();
    clock += 5_000;
    s.touch();
    expect(s.snapshot().lastInputAt).toBe(clock);
    ws.receive({ type: "ended", reason: "exited", exit_status: 0, duration_seconds: 5 });
    const ended = clock;
    clock += 5_000;
    s.touch();
    expect(s.snapshot().lastInputAt).toBe(ended);
  });

  it("uploads into its own session once opened, and counts an upload's progress as activity", async () => {
    vi.stubGlobal("XMLHttpRequest", FakeXhr);
    FakeXhr.reset();
    const fresh = make();
    await expect(fresh.transfers.upload(new File(["hi"], "a.txt"), "/", false)).resolves.toMatchObject({
      state: "failed",
      detail: "not_live",
    });
    fresh.dispose();

    const { s } = await connected();
    void s.transfers.upload(new File(["hi"], "a.txt"), "/tmp", false);
    expect(FakeXhr.made[0].url).toBe("/api/remote-sessions/r1/files/content?path=%2Ftmp%2Fa.txt&replace=false");
    clock += 5_000;
    FakeXhr.made[0].progress(1, 2);
    expect(s.snapshot().lastInputAt).toBe(clock);
  });

  it("keeps the count of watchers", async () => {
    const { s, ws } = await connected();
    ws.receive({ type: "watchers", count: 1 });
    expect(s.snapshot().watchers).toBe(1);
    ws.receive({ type: "watchers", count: 0 });
    expect(s.snapshot().watchers).toBe(0);
  });
});

describe("TerminalSession output and input", () => {
  it("writes the output that came before attach in order once the terminal exists", async () => {
    const s = make();
    const started = s.start();
    const ws = socket();
    ws.open();
    ws.receive({ type: "accepted" });
    await started;
    ws.receive({ type: "opened", session_id: "r1", idle_seconds: 900 });
    ws.receiveBinary(ascii("one "));
    ws.receiveBinary(ascii("two "));
    s.attach(document.createElement("div"));
    await settle();
    ws.receiveBinary(ascii("three"));
    expect(terminals[0].text()).toBe("one two three");
  });

  it("sends what is typed as a binary frame and sets lastInputAt", async () => {
    const { s, ws, term } = await connected();
    clock = 1_005_000;
    term.type("ls\r");
    expect(ws.binary.map((b) => new TextDecoder().decode(b))).toEqual(["ls\r"]);
    expect(s.snapshot().lastInputAt).toBe(1_005_000);
  });

  it("sends a 40,000-character paste as 3 frames", async () => {
    const { ws, term } = await connected();
    term.type("x".repeat(40_000));
    expect(ws.binary.map((b) => b.length)).toEqual([16384, 16384, 7232]);
  });
});

describe("TerminalSession attach and fit", () => {
  it("opens the terminal once, and a second attach elsewhere moves the host", async () => {
    const { s, el, term } = await connected();
    expect(terminals).toHaveLength(1);
    expect(term.opened).toHaveLength(1);
    const host = term.opened[0];
    expect(host.parentElement).toBe(el);
    expect(term.fit).toHaveBeenCalled();
    const other = document.createElement("div");
    s.attach(other);
    await settle();
    expect(terminals).toHaveLength(1);
    expect(term.opened).toHaveLength(1);
    expect(host.parentElement).toBe(other);
    expect(el.children).toHaveLength(0);
    s.detach();
    expect(host.parentElement).toBeNull();
  });

  it("sends one resize when fit gives a new size, and none when it does not", async () => {
    const { s, ws, term } = await connected();
    expect(ws.sent.filter((m) => (m as { type: string }).type === "resize")).toEqual([]);
    term.fit.mockImplementation(() => term.resizeTo(120, 40));
    s.fit();
    s.fit();
    expect(ws.sent.filter((m) => (m as { type: string }).type === "resize")).toEqual([
      { type: "resize", cols: 120, rows: 40 },
    ]);
  });
});

describe("TerminalSession ends", () => {
  it("keeps the reason, the exit status and the duration of ended", async () => {
    const { s, ws } = await connected();
    ws.receive({ type: "ended", reason: "exited", exit_status: 0, duration_seconds: 42 });
    ws.drop(1000);
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "exited", exitStatus: 0, durationSeconds: 42 });
  });

  it("keeps the note of an Owner's end", async () => {
    const { s, ws } = await connected();
    ws.receive({ type: "ended", reason: "terminated", exit_status: null, duration_seconds: 7, note: "Maintenance" });
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "terminated", endNote: "Maintenance" });
  });

  it("ends disconnected on a close after opened", async () => {
    const { s, ws } = await connected();
    ws.drop(1006);
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "disconnected" });
  });

  it("ends signed_out on a close with 4401", async () => {
    const { s, ws } = await connected();
    ws.drop(4401);
    expect(s.snapshot()).toMatchObject({ state: "ended", detail: "signed_out" });
  });

  it("sends nothing typed after the end", async () => {
    const { ws, term } = await connected();
    ws.drop(1006);
    term.type("ls");
    expect(ws.binary).toEqual([]);
  });
});

describe("TerminalSession snapshot", () => {
  it("keeps its identity until a change, and tells onChange", async () => {
    const s = make();
    const first = s.snapshot();
    expect(s.snapshot()).toBe(first);
    const started = s.start();
    socket().open();
    socket().receive({ type: "accepted" });
    await started;
    socket().receive({ type: "opened", session_id: "r1", idle_seconds: 900 });
    expect(onChange).toHaveBeenCalled();
    const second = s.snapshot();
    expect(second).not.toBe(first);
    expect(s.snapshot()).toBe(second);
  });
});

describe("TerminalSession selection", () => {
  it("has no selection at first", () => {
    const s = make();
    expect(s.snapshot().selectedLines).toBe(0);
    expect(s.selection()).toBe("");
  });

  it("counts the selected lines and answers the selected text", async () => {
    const { s, term } = await connected();
    onChange.mockClear();
    term.select("df -h\n/dev/sda1  20G\n");
    expect(s.snapshot().selectedLines).toBe(3);
    expect(s.selection()).toBe("df -h\n/dev/sda1  20G\n");
    expect(onChange).toHaveBeenCalled();
  });

  it("is back to 0 lines when the selection is cleared", async () => {
    const { s, term } = await connected();
    term.select("uptime");
    expect(s.snapshot().selectedLines).toBe(1);
    term.select("");
    expect(s.snapshot().selectedLines).toBe(0);
    expect(s.selection()).toBe("");
  });

  it("stops following the selection once disposed", async () => {
    const { s, term } = await connected();
    s.dispose();
    onChange.mockClear();
    term.select("uptime");
    expect(onChange).not.toHaveBeenCalled();
    expect(s.snapshot().selectedLines).toBe(0);
  });
});

describe("TerminalSession.dispose", () => {
  it("closes the socket and disposes the terminal", async () => {
    const { s, ws, term } = await connected();
    onChange.mockClear();
    s.dispose();
    expect(ws.closedByClient).toBe(true);
    expect(term.disposed).toBe(true);
    expect(term.opened[0].parentElement).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("disposes a terminal that arrives after dispose", async () => {
    const s = make();
    s.attach(document.createElement("div"));
    s.dispose();
    await settle();
    expect(terminals[0].disposed).toBe(true);
    expect(terminals[0].opened).toEqual([]);
  });
});
