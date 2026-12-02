import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory } from "@/__tests__/helpers/stub-guacamole";
import type { DesktopInfo } from "@/lib/desktop/session";
import type { TerminalInfo } from "@/lib/terminal/session";
import { MAX_TERMINALS, TerminalStore } from "@/lib/terminal/store";
import { stubFactory } from "@/lib/terminal/__tests__/stub-terminal";

const LOCATION = { protocol: "http:", host: "localhost:3000" };

let store: TerminalStore;
let ids: number;

function info(name: string): TerminalInfo {
  return { serverId: `id-${name}`, serverName: name, account: "ops", reason: null };
}

const SIZE = { width: 1280, height: 720, dpi: 96 };

function desktopInfo(name: string): DesktopInfo {
  return { serverId: `id-${name}`, serverName: name, protocol: "rdp", accountId: "a1", accountLabel: "ops", reason: null };
}

function latest(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

/** Open a terminal on `name` that the socket accepts and opens. */
async function openOne(name: string): Promise<string> {
  const result = store.open(info(name));
  const ws = latest();
  ws.open();
  ws.receive({ type: "accepted" });
  const r = await result;
  ws.receive({ type: "opened", session_id: `r-${name}`, idle_seconds: 900 });
  if (!r.ok) throw new Error("not opened");
  return r.id;
}

/** Open a desktop on `name` that the socket accepts and opens. */
async function openDesktop(name: string): Promise<string> {
  const result = store.openDesktop(desktopInfo(name), SIZE);
  const ws = latest();
  ws.open();
  ws.receive({ type: "accepted" });
  const r = await result;
  ws.receive({ type: "opened", session_id: `r-${name}`, protocol: "rdp", idle_seconds: 900, clipboard: false, drive: false });
  if (!r.ok) throw new Error("not opened");
  return r.id;
}

function names(): string[] {
  return store.snapshot().sessions.map((s) => s.info.serverName);
}

beforeEach(() => {
  installFakeWebSocket();
  ids = 0;
  store = new TerminalStore({
    createTerminal: stubFactory().factory,
    createGuacClient: stubGuacFactory().factory,
    newId: () => `t${++ids}`,
    location: LOCATION,
  });
});

afterEach(() => {
  store.dispose();
});

describe("TerminalStore", () => {
  it("adds an opened terminal as the active tab", async () => {
    const id = await openOne("web-1");
    expect(id).toBe("t1");
    expect(store.snapshot()).toMatchObject({ activeId: "t1" });
    expect(store.snapshot().sessions).toHaveLength(1);
    expect(store.session("t1")?.snapshot().state).toBe("connected");
  });

  it("removes the tab again when the start is refused, and the active tab comes back", async () => {
    await openOne("web-1");
    const result = store.open(info("web-2"));
    expect(store.snapshot().activeId).toBe("t2");
    latest().open();
    latest().receive({ type: "refused", detail: "second_factor_required" });
    await expect(result).resolves.toEqual({ ok: false, detail: "second_factor_required" });
    expect(names()).toEqual(["web-1"]);
    expect(store.snapshot().activeId).toBe("t1");
    expect(store.session("t2")).toBeUndefined();
  });

  it("selects a tab", async () => {
    await openOne("web-1");
    await openOne("web-2");
    store.select("t1");
    expect(store.snapshot().activeId).toBe("t1");
    store.select("nope");
    expect(store.snapshot().activeId).toBe("t1");
  });

  it("moves the active tab to a neighbour on close", async () => {
    await openOne("a");
    await openOne("b");
    await openOne("c");
    store.select("t2");
    const ws = FakeWebSocket.instances[1];
    store.close("t2");
    expect(ws.closedByClient).toBe(true);
    expect(names()).toEqual(["a", "c"]);
    expect(store.snapshot().activeId).toBe("t3");
    store.close("t3");
    expect(store.snapshot().activeId).toBe("t1");
    store.close("t1");
    expect(store.snapshot()).toMatchObject({ activeId: null, sessions: [] });
  });

  it("keeps the active tab when another one closes", async () => {
    await openOne("a");
    await openOne("b");
    store.close("t1");
    expect(store.snapshot().activeId).toBe("t2");
  });

  it("replaces a tab in place on reconnect", async () => {
    await openOne("a");
    await openOne("b");
    await openOne("c");
    latest().drop(1006);
    store.select("t2");
    FakeWebSocket.instances[1].drop(1006);
    const result = store.reconnect("t2");
    const ws = latest();
    expect(FakeWebSocket.instances).toHaveLength(4);
    expect(store.snapshot().sessions.map((s) => s.id)).toEqual(["t1", "t4", "t3"]);
    expect(store.snapshot().activeId).toBe("t4");
    ws.open();
    expect(ws.sent[0]).toMatchObject({ type: "open", server_id: "id-b", account: "ops" });
    ws.receive({ type: "accepted" });
    await expect(result).resolves.toEqual({ ok: true, id: "t4" });
  });

  it("keeps a reconnected tab that is refused, showing the refusal", async () => {
    await openOne("a");
    latest().drop(1006);
    const result = store.reconnect("t1");
    latest().open();
    latest().receive({ type: "refused", detail: "outside_allowed_hours" });
    await result;
    expect(store.snapshot().sessions).toMatchObject([{ id: "t2", state: "refused" }]);
  });

  it("counts the connected terminals", async () => {
    expect(store.connectedCount()).toBe(0);
    await openOne("a");
    await openOne("b");
    expect(store.connectedCount()).toBe(2);
    latest().drop(1006);
    expect(store.connectedCount()).toBe(1);
  });

  it("answers too_many_sessions for an 11th terminal without opening a socket", async () => {
    for (let i = 0; i < MAX_TERMINALS; i++) await openOne(`s${i}`);
    expect(MAX_TERMINALS).toBe(10);
    const before = FakeWebSocket.instances.length;
    await expect(store.open(info("one-more"))).resolves.toEqual({ ok: false, detail: "too_many_sessions" });
    expect(FakeWebSocket.instances).toHaveLength(before);
    expect(store.snapshot().sessions).toHaveLength(MAX_TERMINALS);
  });

  it("tells subscribers of changes and keeps the snapshot until one", async () => {
    let calls = 0;
    const unsubscribe = store.subscribe(() => calls++);
    const empty = store.snapshot();
    expect(store.snapshot()).toBe(empty);
    expect(empty).toMatchObject({ version: 0, sessions: [], activeId: null });
    await openOne("a");
    expect(calls).toBeGreaterThan(0);
    const after = store.snapshot();
    expect(after).not.toBe(empty);
    expect(after.version).toBeGreaterThan(0);
    expect(store.snapshot()).toBe(after);
    unsubscribe();
    const seen = calls;
    latest().drop(1006);
    expect(calls).toBe(seen);
    expect(store.snapshot().sessions[0].state).toBe("ended");
  });

  it("closes every socket on dispose", async () => {
    await openOne("a");
    await openOne("b");
    store.dispose();
    expect(FakeWebSocket.instances.every((ws) => ws.closedByClient)).toBe(true);
  });

  it("keeps a terminal and a desktop as two tabs of one list", async () => {
    await openOne("web-1");
    const id = await openDesktop("win-1");
    expect(id).toBe("t2");
    expect(latest().url).toBe("ws://localhost:3000/api/ws/desktop");
    expect(latest().sent[0]).toMatchObject({ type: "open", server_id: "id-win-1", account_id: "a1", width: 1280 });
    expect(store.snapshot().sessions.map((s) => s.kind)).toEqual(["terminal", "desktop"]);
    expect(store.snapshot().activeId).toBe("t2");
    expect(store.session("t2")?.snapshot()).toMatchObject({ kind: "desktop", state: "connected" });
    expect(store.terminal("t1")?.snapshot().kind).toBe("terminal");
    expect(store.terminal("t2")).toBeUndefined();
    expect(store.connectedCount()).toBe(2);
  });

  it("removes a desktop's tab again when it is refused", async () => {
    await openOne("web-1");
    const result = store.openDesktop(desktopInfo("win-1"), SIZE);
    latest().open();
    latest().receive({ type: "refused", detail: "host_key_not_pinned" });
    await expect(result).resolves.toEqual({ ok: false, detail: "host_key_not_pinned" });
    expect(names()).toEqual(["web-1"]);
    expect(store.snapshot().activeId).toBe("t1");
  });

  it("counts terminals and desktops together against the limit", async () => {
    for (let i = 0; i < MAX_TERMINALS / 2; i++) {
      await openOne(`t${i}`);
      await openDesktop(`d${i}`);
    }
    const before = FakeWebSocket.instances.length;
    await expect(store.openDesktop(desktopInfo("one-more"), SIZE)).resolves.toEqual({
      ok: false,
      detail: "too_many_sessions",
    });
    await expect(store.open(info("one-more"))).resolves.toEqual({ ok: false, detail: "too_many_sessions" });
    expect(FakeWebSocket.instances).toHaveLength(before);
    expect(store.snapshot().sessions).toHaveLength(MAX_TERMINALS);
  });

  it("closes a desktop's tab and its socket", async () => {
    await openOne("web-1");
    await openDesktop("win-1");
    const ws = latest();
    store.close("t2");
    expect(ws.closedByClient).toBe(true);
    expect(names()).toEqual(["web-1"]);
    expect(store.snapshot().activeId).toBe("t1");
  });

  it("reconnects a desktop in its tab's place, at its last size", async () => {
    await openDesktop("win-1");
    store.session("t1")?.fit(1600, 900);
    latest().drop(1006);
    const result = store.reconnect("t1");
    const ws = latest();
    expect(store.snapshot().sessions).toMatchObject([{ id: "t2", kind: "desktop" }]);
    expect(store.snapshot().activeId).toBe("t2");
    ws.open();
    expect(ws.sent[0]).toMatchObject({
      type: "open",
      server_id: "id-win-1",
      account_id: "a1",
      width: 1600,
      height: 900,
      dpi: 96,
    });
    ws.receive({ type: "accepted" });
    await expect(result).resolves.toEqual({ ok: true, id: "t2" });
  });
});
