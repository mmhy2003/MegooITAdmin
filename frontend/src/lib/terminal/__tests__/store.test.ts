import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory } from "@/__tests__/helpers/stub-guacamole";
import type { DesktopInfo, DesktopSession } from "@/lib/desktop/session";
import { DEFAULT_SETTINGS, type LogSource, type ViewState } from "@/lib/logs/sources";
import type { TerminalInfo } from "@/lib/terminal/session";
import { MAX_CHAT_TABS, MAX_LOG_TABS, MAX_TERMINALS, TerminalStore, type OpenOptions } from "@/lib/terminal/store";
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
async function openOne(name: string, options?: OpenOptions): Promise<string> {
  const result = store.open(info(name), options);
  const ws = latest();
  ws.open();
  ws.receive({ type: "accepted" });
  const r = await result;
  ws.receive({ type: "opened", session_id: `r-${name}`, idle_seconds: 900 });
  if (!r.ok) throw new Error("not opened");
  return r.id;
}

/** Open a desktop on `name` that the socket accepts and opens. */
async function openDesktop(name: string, options?: OpenOptions): Promise<string> {
  const result = store.openDesktop(desktopInfo(name), SIZE, options);
  const ws = latest();
  ws.open();
  ws.receive({ type: "accepted" });
  const r = await result;
  ws.receive({ type: "opened", session_id: `r-${name}`, protocol: "rdp", idle_seconds: 900, clipboard: false, drive: false });
  if (!r.ok) throw new Error("not opened");
  return r.id;
}

function names(): string[] {
  return store.snapshot().sessions.map((s) => (s.kind === "logs" || s.kind === "chat" ? s.id : s.info.serverName));
}

function layout(): { shownIds: string[]; activeId: string | null; sizes: number[] } {
  const { shownIds, activeId, sizes } = store.snapshot();
  return { shownIds, activeId, sizes };
}

const THIRD = 1 / 3;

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
    expect(store.terminal("t1")?.snapshot().state).toBe("connected");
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
    expect(store.snapshot().sessions[0]).toMatchObject({ state: "ended" });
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
    (store.session("t1") as DesktopSession).fit(1600, 900);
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

describe("TerminalStore layout", () => {
  it("opens alone: one shown, focused, full width", async () => {
    expect(layout()).toEqual({ shownIds: [], activeId: null, sizes: [] });
    await openOne("a");
    await openOne("b");
    expect(layout()).toEqual({ shownIds: ["t2"], activeId: "t2", sizes: [1] });
  });

  it("opens beside: two shown in strip order, equal sizes", async () => {
    await openOne("a");
    await openDesktop("b", { beside: true });
    expect(layout()).toEqual({ shownIds: ["t1", "t2"], activeId: "t2", sizes: [0.5, 0.5] });
    store.select("t1");
    await openOne("c", { beside: true });
    expect(layout()).toEqual({ shownIds: ["t1", "t3"], activeId: "t3", sizes: [0.5, 0.5] });
  });

  it("beside with three shown replaces the focused pane", async () => {
    await openOne("a");
    await openOne("b", { beside: true });
    await openOne("c", { beside: true });
    store.focus("t2");
    await openOne("d", { beside: true });
    expect(layout()).toEqual({ shownIds: ["t1", "t3", "t4"], activeId: "t4", sizes: [THIRD, THIRD, THIRD] });
  });

  it("a refused start restores the layout", async () => {
    await openOne("a");
    await openOne("b", { beside: true });
    store.resize([0.3, 0.7]);
    store.focus("t1");
    const before = layout();
    const result = store.open(info("c"), { beside: true });
    expect(layout()).toEqual({ shownIds: ["t1", "t2", "t3"], activeId: "t3", sizes: [THIRD, THIRD, THIRD] });
    latest().open();
    latest().receive({ type: "refused", detail: "second_factor_required" });
    await result;
    expect(layout()).toEqual(before);
    const desktop = store.openDesktop(desktopInfo("d"), SIZE);
    expect(layout()).toEqual({ shownIds: ["t4"], activeId: "t4", sizes: [1] });
    latest().open();
    latest().receive({ type: "refused", detail: "host_key_not_pinned" });
    await desktop;
    expect(layout()).toEqual(before);
  });

  it("select shows one alone", async () => {
    await openOne("a");
    await openOne("b", { beside: true });
    await openOne("c", { beside: true });
    store.select("t2");
    expect(layout()).toEqual({ shownIds: ["t2"], activeId: "t2", sizes: [1] });
    const snapshot = store.snapshot();
    store.select("t2");
    expect(store.snapshot()).toBe(snapshot);
  });

  it("toggleShown adds, focuses, and refuses a fourth", async () => {
    for (const name of ["a", "b", "c", "d"]) await openOne(name);
    expect(store.toggleShown("t1")).toBe(true);
    expect(layout()).toEqual({ shownIds: ["t1", "t4"], activeId: "t1", sizes: [0.5, 0.5] });
    expect(store.toggleShown("t2")).toBe(true);
    expect(layout()).toEqual({ shownIds: ["t1", "t2", "t4"], activeId: "t2", sizes: [THIRD, THIRD, THIRD] });
    const snapshot = store.snapshot();
    expect(store.toggleShown("t3")).toBe(false);
    expect(store.toggleShown("nope")).toBe(false);
    expect(store.snapshot()).toBe(snapshot);
  });

  it("toggleShown takes out and focus moves to the left", async () => {
    await openOne("a");
    await openOne("b", { beside: true });
    await openOne("c", { beside: true });
    store.resize([0.2, 0.3, 0.5]);
    expect(store.toggleShown("t3")).toBe(true);
    expect(layout()).toEqual({ shownIds: ["t1", "t2"], activeId: "t2", sizes: [0.5, 0.5] });
    expect(store.toggleShown("t1")).toBe(true);
    expect(layout()).toEqual({ shownIds: ["t2"], activeId: "t2", sizes: [1] });
    store.toggleShown("t3");
    store.focus("t2");
    store.toggleShown("t1");
    store.focus("t1");
    expect(store.toggleShown("t1")).toBe(true);
    expect(layout()).toEqual({ shownIds: ["t2", "t3"], activeId: "t2", sizes: [0.5, 0.5] });
    store.focus("t2");
    expect(store.toggleShown("t2")).toBe(true);
    expect(layout()).toEqual({ shownIds: ["t3"], activeId: "t3", sizes: [1] });
  });

  it("toggleShown refuses the only shown", async () => {
    await openOne("a");
    const snapshot = store.snapshot();
    expect(store.toggleShown("t1")).toBe(false);
    expect(store.snapshot()).toBe(snapshot);
  });

  it("focus ignores a hidden tab", async () => {
    await openOne("a");
    await openOne("b");
    await openOne("c", { beside: true });
    store.focus("t1");
    expect(layout()).toEqual({ shownIds: ["t2", "t3"], activeId: "t3", sizes: [0.5, 0.5] });
    store.focus("t2");
    expect(layout().activeId).toBe("t2");
  });

  it("resize keeps sizes of the right length only", async () => {
    await openOne("a");
    await openOne("b", { beside: true });
    for (const sizes of [[1], [0.5, 0, 0.5], [1, 0], [-1, 2], [0.2, 0.3, 0.5]]) store.resize(sizes);
    expect(layout().sizes).toEqual([0.5, 0.5]);
    store.resize([1, 3]);
    expect(layout().sizes).toEqual([0.25, 0.75]);
  });

  it("closing a shown pane gives its space to the others", async () => {
    await openOne("a");
    await openOne("b", { beside: true });
    await openOne("c", { beside: true });
    store.resize([0.2, 0.3, 0.5]);
    store.focus("t2");
    store.close("t2");
    expect(layout()).toEqual({ shownIds: ["t1", "t3"], activeId: "t1", sizes: [0.5, 0.5] });
  });

  it("closing the last shown shows the neighbour alone", async () => {
    await openOne("a");
    await openOne("b");
    await openOne("c", { beside: true });
    store.select("t3");
    store.close("t3");
    expect(layout()).toEqual({ shownIds: ["t2"], activeId: "t2", sizes: [1] });
    store.close("t2");
    expect(layout()).toEqual({ shownIds: ["t1"], activeId: "t1", sizes: [1] });
    store.close("t1");
    expect(layout()).toEqual({ shownIds: [], activeId: null, sizes: [] });
  });

  it("closing a hidden tab keeps the layout", async () => {
    await openOne("a");
    await openOne("b");
    await openOne("c", { beside: true });
    store.resize([0.4, 0.6]);
    store.focus("t2");
    const before = layout();
    store.close("t1");
    expect(layout()).toEqual(before);
  });

  it("reconnect keeps the pane shown", async () => {
    await openOne("a");
    await openOne("b", { beside: true });
    store.resize([0.4, 0.6]);
    store.focus("t1");
    FakeWebSocket.instances[0].drop(1006);
    void store.reconnect("t1");
    expect(layout()).toEqual({ shownIds: ["t3", "t2"], activeId: "t3", sizes: [0.4, 0.6] });
  });
});

describe("TerminalStore log tabs", () => {
  const JOURNAL: LogSource = { kind: "journal", server_id: "s-1", unit: "nginx.service", priority: null, this_boot: false };
  const logView = (): ViewState => ({ sources: [JOURNAL], settings: DEFAULT_SETTINGS });
  const logSockets = () => FakeWebSocket.instances.filter((ws) => ws.url.endsWith("/api/ws/logs"));
  const actives = (ws: FakeWebSocket) => ws.sent.filter((m) => (m as { type: string }).type === "active").length;

  function openLogs(options?: OpenOptions): string {
    const result = store.openLogs(logView(), options);
    if (!result.ok) throw new Error(result.detail);
    return result.id;
  }

  it("openLogs adds a shown log tab", async () => {
    await openOne("a");
    const id = openLogs({ beside: true });
    const tab = store.snapshot().sessions.find((s) => s.id === id);
    expect(tab).toMatchObject({ kind: "logs", view: logView() });
    expect(layout()).toEqual({ shownIds: ["t1", id], activeId: id, sizes: [0.5, 0.5] });
    expect(store.logTab(id)?.feed).toBeDefined();
    expect(logSockets()).toHaveLength(1);
  });

  it("a sixth log tab is refused", () => {
    for (let i = 0; i < MAX_LOG_TABS; i++) openLogs();
    const before = store.snapshot();
    expect(store.openLogs(logView())).toEqual({ ok: false, detail: "too_many_log_tabs" });
    expect(store.snapshot()).toBe(before);
    expect(logSockets()).toHaveLength(MAX_LOG_TABS);
  });

  it("log tabs do not count towards ten sessions", async () => {
    for (let i = 0; i < MAX_LOG_TABS; i++) openLogs();
    for (let i = 0; i < MAX_TERMINALS; i++) await openOne(`web-${i}`);
    expect(store.snapshot().sessions).toHaveLength(MAX_TERMINALS + MAX_LOG_TABS);
    expect(await store.open(info("one-more"))).toEqual({ ok: false, detail: "too_many_sessions" });
  });

  it("connectedCount leaves log tabs out", async () => {
    await openOne("a");
    openLogs();
    logSockets()[0].open();
    expect(store.connectedCount()).toBe(1);
  });

  it("active reaches shown log tabs only", async () => {
    const shown = openLogs();
    const hidden = openLogs();
    store.select(shown);
    const [first, second] = logSockets();
    first.open();
    second.open();
    store.active();
    expect(actives(first)).toBe(1);
    expect(actives(second)).toBe(0);
    expect(store.logTab(hidden)).toBeDefined();
  });

  it("setLogView gives the tab its new view", () => {
    const id = openLogs();
    const next = { sources: [JOURNAL], settings: { ...DEFAULT_SETTINGS, wrap: !DEFAULT_SETTINGS.wrap } };
    store.setLogView(id, next);
    expect(store.snapshot().sessions.find((s) => s.id === id)).toMatchObject({ kind: "logs", view: next });
  });

  it("reconnect of a log tab is refused", async () => {
    const id = openLogs();
    expect(await store.reconnect(id)).toEqual({ ok: false, detail: "not_found" });
    expect(store.logTab(id)).toBeDefined();
  });

  it("closing a log tab closes its socket", () => {
    const id = openLogs();
    const [ws] = logSockets();
    ws.open();
    store.close(id);
    expect(ws.closedByClient).toBe(true);
    expect(store.snapshot().sessions).toEqual([]);
    expect(store.logTab(id)).toBeUndefined();
  });

  it("dispose closes log sockets", () => {
    openLogs();
    const [ws] = logSockets();
    ws.open();
    store.dispose();
    expect(ws.closedByClient).toBe(true);
  });
});

describe("TerminalStore chat tabs", () => {
  const ABOUT = { serverId: "srv1", serverName: "web-1" };
  const chatSockets = () => FakeWebSocket.instances.filter((ws) => ws.url.endsWith("/api/ws/agent-session"));

  function openChat(target: { sessionId?: string; about?: typeof ABOUT } = {}, options?: OpenOptions): string {
    const result = store.openChat(target, options);
    if (!result.ok) throw new Error(result.detail);
    return result.id;
  }

  it("openChat about a server adds a shown chat tab", async () => {
    await openOne("a");
    const id = openChat({ about: ABOUT }, { beside: true });
    expect(store.snapshot().sessions.find((s) => s.id === id)).toEqual({
      kind: "chat",
      id,
      sessionId: null,
      title: "About web-1",
      state: "new",
      about: ABOUT,
    });
    expect(layout()).toEqual({ shownIds: ["t1", id], activeId: id, sizes: [0.5, 0.5] });
    expect(store.chatTab(id)?.chat.snapshot().draft.about).toEqual(ABOUT);
  });

  it("openChat on a session watches it, shown alone", async () => {
    await openOne("a");
    const id = openChat({ sessionId: "s1" });
    expect(store.snapshot().sessions.find((s) => s.id === id)).toMatchObject({ kind: "chat", sessionId: "s1" });
    expect(layout()).toEqual({ shownIds: [id], activeId: id, sizes: [1] });
    const [ws] = chatSockets();
    ws.open();
    expect(ws.sent).toEqual([{ type: "watch", session_id: "s1", after: 0 }]);
  });

  it("a sixth chat tab is refused", () => {
    for (let i = 0; i < MAX_CHAT_TABS; i++) openChat();
    const before = store.snapshot();
    expect(store.openChat({})).toEqual({ ok: false, detail: "too_many_chat_tabs" });
    expect(store.snapshot()).toBe(before);
  });

  it("chat tabs count neither towards ten sessions nor the connected ones", async () => {
    for (let i = 0; i < MAX_CHAT_TABS; i++) openChat({ sessionId: `s${i}` });
    for (const ws of chatSockets()) ws.open();
    for (let i = 0; i < MAX_TERMINALS; i++) await openOne(`web-${i}`);
    expect(store.snapshot().sessions).toHaveLength(MAX_TERMINALS + MAX_CHAT_TABS);
    expect(store.connectedCount()).toBe(MAX_TERMINALS);
    expect(await store.open(info("one-more"))).toEqual({ ok: false, detail: "too_many_sessions" });
  });

  it("chatTab answers chat tabs only, and chatTabs lists them in strip order", async () => {
    const terminal = await openOne("a");
    const first = openChat({ about: ABOUT });
    const second = openChat({ sessionId: "s1" });
    expect(store.chatTab(terminal)).toBeUndefined();
    expect(store.chatTab(first)?.id).toBe(first);
    expect(store.chatTabs().map((tab) => tab.id)).toEqual([first, second]);
  });

  it("a chat tab's change reaches the store's snapshot", () => {
    const id = openChat({ sessionId: "s1" });
    const [ws] = chatSockets();
    ws.open();
    ws.receive({
      type: "session",
      session: {
        id: "s1", user_id: "u1", agent_profile_id: "p1", profile_name: "Ops", backend: "litellm", model: null,
        title: "Disk", started_at: "2026-12-13T10:00:00Z", ended_at: null, turn_in_progress: true, input_tokens: 0,
        output_tokens: 0, cost_microusd: null, write_ups: [],
      },
      rows: [],
      proposals: [],
      open: [],
    });
    expect(store.snapshot().sessions.find((s) => s.id === id)).toMatchObject({ title: "Disk", state: "working" });
  });

  it("reconnect of a chat tab is refused", async () => {
    const id = openChat();
    expect(await store.reconnect(id)).toEqual({ ok: false, detail: "not_found" });
    expect(store.chatTab(id)).toBeDefined();
  });

  it("closing a chat tab closes its socket", () => {
    const id = openChat({ sessionId: "s1" });
    const [ws] = chatSockets();
    ws.open();
    store.close(id);
    expect(ws.closedByClient).toBe(true);
    expect(store.chatTab(id)).toBeUndefined();
  });
});
