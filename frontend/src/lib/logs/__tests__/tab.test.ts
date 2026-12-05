import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { apiFetch } from "@/lib/api";
import type { Container } from "@/lib/checks";
import { DEFAULT_SETTINGS, encodeSource, wire, type LogSource, type ViewState } from "@/lib/logs/sources";
import type { PaneState, SocketState, StoreSnapshot } from "@/lib/logs/store";
import { LOG_TABS_FULL_TEXT, LogTab, logTabTitle, statusOf } from "@/lib/logs/tab";
import type { Server } from "@/lib/servers";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const A = "6f1c2a8e-4b3d-4e5f-9a0b-1c2d3e4f5a6b";
const B = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";
const CONTAINER: LogSource = { kind: "container", server_id: A, container_id: "3f2a9b8c7d6e", name: "web" };
const RECREATED: LogSource = { ...CONTAINER, container_id: "9e8d7c6b5a4f" };
const JOURNAL: LogSource = { kind: "journal", server_id: A, unit: "nginx.service", priority: null, this_boot: false };
const FILE: LogSource = { kind: "file", server_id: A, path: "/var/log/syslog" };
const OTHER: LogSource = { kind: "file", server_id: B, path: "/var/log/auth.log" };

function view(...sources: LogSource[]): ViewState {
  return { sources, settings: DEFAULT_SETTINGS };
}

function listed(container_id: string, name: string): Container {
  return {
    container_id, runtime: "docker", name, image: "nginx:1.27", compose_project: null, compose_service: null,
    state: "running", status: "Up 2 hours", first_seen_at: "2026-11-28T08:00:00Z", last_seen_at: "2026-11-28T09:00:00Z",
  };
}

function server(id: string, name: string): Server {
  return {
    id, name, address: `${name}.example.com`, port: 22, os: "linux", role: null, tags: [], group_id: "g-1",
    group_name: "staging", connection_settings: { username: "megoo", terminal_accounts: [] }, host_key: null,
    created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-01T00:00:00Z", can_manage: true,
    host_key_state: "pinned", host_key_fingerprint: null, host_key_type: null, host_key_pinned_at: null,
    host_key_changed_at: null, host_key_offered: null, can_connect: true, can_view_logs: true,
    can_view_processes: false, can_manage_processes: false, can_manage_services: false,
    metrics_interval_seconds: 5, monitoring: null, desktop_protocol: null, desktop_account_count: 0,
    can_connect_desktop: false, certificate: null,
  };
}

/** A store snapshot with one entry per state given. */
function snap(states: PaneState["state"][], socket: SocketState = "live", idle = false): StoreSnapshot {
  const entries = states.map((state, i) => ({
    id: `e${i}`, source: JOURNAL, rows: [], trimmed: 0, state: { state } as PaneState, skipped: 0, retries: 0,
    wireId: null, run: 0,
  }));
  return { version: 1, entries, socket, idle };
}

let containers: Container[] = [];
let tabs: LogTab[] = [];

function make(v: ViewState, onChange: () => void = () => {}): LogTab {
  const tab = new LogTab("t1", v, { onChange });
  tabs.push(tab);
  return tab;
}

function flush(): Promise<void> {
  return new Promise((resolve) => setImmediate(resolve));
}

function socket(): FakeWebSocket {
  expect(FakeWebSocket.instances).toHaveLength(1);
  return FakeWebSocket.instances[0];
}

const subscribes = (ws: FakeWebSocket) => ws.sent.filter((m) => (m as { type: string }).type === "subscribe");

/** Opens the socket and answers the subscription with ids s0, s1… */
function follow(ws: FakeWebSocket, sources: LogSource[]) {
  ws.open();
  ws.receive({ type: "subscribed", sources: sources.map((s, i) => ({ id: `s${i}`, source: wire(s) })), denied: [] });
}

const line = (seq: number) => ({ seq, time: "2026-11-28T09:00:00Z", text: `line ${seq}` });

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    cb(0);
    return 0;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
  installFakeWebSocket();
  containers = [listed("3f2a9b8c7d6e", "web")];
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === `/servers/${A}/containers`) return containers;
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  for (const tab of tabs) tab.dispose();
  tabs = [];
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("statusOf", () => {
  it("is empty without sources", () => {
    expect(statusOf(snap([]), 0)).toBe("empty");
  });

  it("is connecting before the backlog", () => {
    expect(statusOf(snap([]), 1)).toBe("connecting");
    expect(statusOf(snap(["opening"]), 1)).toBe("connecting");
    expect(statusOf(snap(["live", "retrying"]), 2)).toBe("connecting");
  });

  it("is live when every source is live on a live socket", () => {
    expect(statusOf(snap(["live", "live"]), 2)).toBe("live");
  });

  it("is paused when idle", () => {
    expect(statusOf(snap(["idle"], "live", true), 1)).toBe("paused");
  });

  it("is ended on a denied or ended source", () => {
    expect(statusOf(snap(["live", "denied"]), 2)).toBe("ended");
    expect(statusOf(snap(["ended", "opening"]), 2)).toBe("ended");
  });

  it("is connecting while the socket reconnects", () => {
    expect(statusOf(snap(["live"], "reconnecting"), 1)).toBe("connecting");
  });
});

describe("LogTab", () => {
  it("says the limit of log tabs", () => {
    expect(LOG_TABS_FULL_TEXT).toBe("Five log tabs are open already. Close one first.");
  });

  it("connects at once and follows its sources", () => {
    const tab = make(view(JOURNAL));
    const ws = socket();
    ws.open();
    expect(subscribes(ws)).toEqual([{ type: "subscribe", sources: [wire(JOURNAL)] }]);
    expect(tab.feed.sources()).toEqual([JOURNAL]);
    expect(tab.snapshot()).toEqual({ kind: "logs", id: "t1", view: view(JOURNAL), status: "connecting" });
    expect(tab.snapshot()).toBe(tab.snapshot());
  });

  it("calls onChange once when the status turns live", () => {
    const onChange = vi.fn();
    const tab = make(view(JOURNAL), onChange);
    const ws = socket();
    follow(ws, [JOURNAL]);
    expect(onChange).not.toHaveBeenCalled();
    const before = tab.snapshot();
    ws.receive({ type: "lines", source: "s0", lines: [line(1)], backlog: true });
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(tab.snapshot()).not.toBe(before);
    expect(tab.snapshot().status).toBe("live");
  });

  it("a hundred lines do not call onChange", () => {
    const onChange = vi.fn();
    const tab = make(view(JOURNAL), onChange);
    const ws = socket();
    follow(ws, [JOURNAL]);
    ws.receive({ type: "lines", source: "s0", lines: [line(0)], backlog: true });
    const count = onChange.mock.calls.length;
    const before = tab.snapshot();
    for (let i = 1; i <= 100; i++) ws.receive({ type: "lines", source: "s0", lines: [line(i)] });
    expect(tab.feed.store.snapshot().entries[0].rows).toHaveLength(101);
    expect(onChange).toHaveBeenCalledTimes(count);
    expect(tab.snapshot()).toBe(before);
  });

  it("setView with new sources subscribes to them; a settings-only change keeps the socket", () => {
    const onChange = vi.fn();
    const tab = make(view(JOURNAL), onChange);
    const ws = socket();
    ws.open();
    tab.setView(view(JOURNAL, FILE));
    expect(subscribes(ws).at(-1)).toEqual({ type: "subscribe", sources: [wire(JOURNAL), wire(FILE)] });
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(tab.snapshot().view).toEqual(view(JOURNAL, FILE));

    const sent = subscribes(ws).length;
    const wrapped: ViewState = { sources: [JOURNAL, FILE], settings: { ...DEFAULT_SETTINGS, wrap: true } };
    tab.setView(wrapped);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(subscribes(ws)).toHaveLength(sent);
    expect(onChange).toHaveBeenCalledTimes(2);
    expect(tab.snapshot().view).toBe(wrapped);
  });

  it("a container swap changes the tab's view and calls onChange", async () => {
    containers = [listed("9e8d7c6b5a4f", "web")];
    const onChange = vi.fn();
    const tab = make(view(CONTAINER, JOURNAL), onChange);
    await flush();
    expect(tab.snapshot().view.sources).toEqual([RECREATED, JOURNAL]);
    expect(tab.snapshot().view.settings).toBe(DEFAULT_SETTINGS);
    expect(onChange).toHaveBeenCalled();
    const ws = socket();
    ws.open();
    expect(subscribes(ws).at(-1)).toEqual({ type: "subscribe", sources: [wire(RECREATED), wire(JOURNAL)] });
    const ids = tab.feed.store.snapshot().entries.map((e) => e.id);
    expect(ids).toEqual([encodeSource(RECREATED), encodeSource(JOURNAL)]);
  });

  it("dispose closes the socket", () => {
    const tab = make(view(JOURNAL));
    const ws = socket();
    ws.open();
    tab.dispose();
    expect(ws.closedByClient).toBe(true);
  });
});

describe("logTabTitle", () => {
  const servers = [server(A, "web-01"), server(B, "db-01")];

  it("names one server and one source", () => {
    expect(logTabTitle(view(JOURNAL), servers)).toEqual({
      server: "web-01",
      source: "Journal · nginx.service",
      serverId: A,
    });
  });

  it("counts two servers", () => {
    expect(logTabTitle(view(OTHER, FILE), servers)).toEqual({ server: "2 servers", source: "2 sources", serverId: B });
  });

  it("counts three sources on one server", () => {
    expect(logTabTitle(view(JOURNAL, FILE, CONTAINER), servers)).toEqual({
      server: "web-01",
      source: "3 sources",
      serverId: A,
    });
  });

  it("says no sources", () => {
    expect(logTabTitle(view(), servers)).toEqual({ server: "", source: "No sources", serverId: null });
  });

  it("names a server it does not know", () => {
    expect(logTabTitle(view(OTHER), [server(A, "web-01")])).toEqual({
      server: "Unknown server",
      source: "File · /var/log/auth.log",
      serverId: B,
    });
  });
});
