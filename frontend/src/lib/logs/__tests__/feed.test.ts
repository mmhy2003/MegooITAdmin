import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { apiFetch } from "@/lib/api";
import type { Container } from "@/lib/checks";
import { LogFeed, type LogFeedOptions } from "@/lib/logs/feed";
import { encodeSource, wire, type LogSource } from "@/lib/logs/sources";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const A = "6f1c2a8e-4b3d-4e5f-9a0b-1c2d3e4f5a6b";
const CONTAINER: LogSource = { kind: "container", server_id: A, container_id: "3f2a9b8c7d6e", name: "web" };
const RECREATED: LogSource = { ...CONTAINER, container_id: "9e8d7c6b5a4f" };
const JOURNAL: LogSource = { kind: "journal", server_id: A, unit: "nginx.service", priority: null, this_boot: false };

function listed(container_id: string, name: string): Container {
  return {
    container_id, runtime: "docker", name, image: "nginx:1.27", compose_project: null, compose_service: null,
    state: "running", status: "Up 2 hours", first_seen_at: "2026-11-28T08:00:00Z", last_seen_at: "2026-11-28T09:00:00Z",
  };
}

let containers: Container[] = [listed("3f2a9b8c7d6e", "web")];
let feeds: LogFeed[] = [];

function make(options: LogFeedOptions = {}): LogFeed {
  const feed = new LogFeed(options);
  feeds.push(feed);
  return feed;
}

/** Lets every pending promise settle: the container lists and what waits on them. */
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
  for (const feed of feeds) feed.dispose();
  feeds = [];
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("LogFeed", () => {
  it("connects on connect() and subscribes to the journal sources", () => {
    const feed = make();
    feed.setSources([JOURNAL]);
    feed.connect();
    const ws = socket();
    ws.open();
    expect(ws.sent).toEqual([{ type: "subscribe", sources: [wire(JOURNAL)] }]);
    expect(feed.sources()).toEqual([JOURNAL]);
  });

  it("opens no socket before connect()", async () => {
    const feed = make();
    feed.setSources([JOURNAL, CONTAINER]);
    await flush();
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("setSources with the same sources sends nothing again", async () => {
    const feed = make();
    feed.connect();
    feed.setSources([CONTAINER, JOURNAL]);
    await flush();
    const ws = socket();
    ws.open();
    const before = subscribes(ws).length;
    feed.setSources([{ ...CONTAINER }, { ...JOURNAL }]);
    await flush();
    expect(subscribes(ws)).toHaveLength(before);
    expect(apiFetch).toHaveBeenCalledTimes(1);
  });

  it("disconnect closes the socket; connect again opens a new one and subscribes to the same sources", () => {
    const feed = make();
    feed.connect();
    feed.setSources([JOURNAL]);
    const first = socket();
    first.open();
    feed.disconnect();
    expect(first.closedByClient).toBe(true);
    expect(feed.store.wanted()).toEqual([]);

    feed.connect();
    expect(FakeWebSocket.instances).toHaveLength(2);
    const second = FakeWebSocket.instances[1];
    second.open();
    expect(subscribes(second)).toEqual([{ type: "subscribe", sources: [wire(JOURNAL)] }]);
  });

  it("swaps a recreated container found by its name and tells onSwapped before subscribing", async () => {
    containers = [listed("9e8d7c6b5a4f", "web")];
    const seen: { sources: LogSource[]; current: LogSource[]; wanted: LogSource[] }[] = [];
    const feed: LogFeed = make({
      onSwapped: (sources) => seen.push({ sources, current: feed.sources(), wanted: feed.store.wanted() }),
    });
    feed.connect();
    feed.setSources([CONTAINER, JOURNAL]);
    await flush();
    expect(seen).toEqual([{ sources: [RECREATED, JOURNAL], current: [RECREATED, JOURNAL], wanted: [] }]);
    expect(feed.sources()).toEqual([RECREATED, JOURNAL]);
    const ws = socket();
    ws.open();
    expect(subscribes(ws).at(-1)).toEqual({ type: "subscribe", sources: [wire(RECREATED), wire(JOURNAL)] });
  });

  it("ignores a container list that arrives after disconnect", async () => {
    let answer: (list: Container[]) => void = () => {};
    vi.mocked(apiFetch).mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    const onSwapped = vi.fn();
    const feed = make({ onSwapped });
    feed.connect();
    feed.setSources([CONTAINER]);
    feed.disconnect();
    answer([listed("9e8d7c6b5a4f", "web")]);
    await flush();
    expect(onSwapped).not.toHaveBeenCalled();
    expect(feed.store.wanted()).toEqual([]);
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("reconnect re-reads the list and swaps a gone container", async () => {
    const onSwapped = vi.fn();
    const feed = make({ onSwapped });
    feed.connect();
    feed.setSources([CONTAINER, JOURNAL]);
    await flush();
    const ws = socket();
    follow(ws, [CONTAINER, JOURNAL]);
    ws.receive({ type: "ended", source: "s0", reason: "not_found" });
    // Compose recreated web after the list was read.
    containers = [listed("9e8d7c6b5a4f", "web")];
    feed.reconnect(encodeSource(CONTAINER));
    await flush();
    expect(apiFetch).toHaveBeenCalledTimes(2);
    expect(onSwapped).toHaveBeenCalledExactlyOnceWith([RECREATED, JOURNAL]);
    expect(feed.sources()).toEqual([RECREATED, JOURNAL]);
    expect(subscribes(ws).at(-1)).toEqual({ type: "subscribe", sources: [wire(RECREATED), wire(JOURNAL)] });
    // The swapped sources are remembered: setting them again changes nothing.
    feed.setSources([RECREATED, JOURNAL]);
    await flush();
    expect(apiFetch).toHaveBeenCalledTimes(2);
  });

  it("reconnect of an ended journal reopens it", () => {
    const feed = make();
    feed.connect();
    feed.setSources([JOURNAL]);
    const ws = socket();
    follow(ws, [JOURNAL]);
    ws.receive({ type: "ended", source: "s0", reason: "exited", status: 0 });
    expect(feed.store.snapshot().entries[0].state.state).toBe("ended");
    feed.reconnect(encodeSource(JOURNAL));
    expect(feed.store.snapshot().entries[0].state.state).toBe("opening");
    expect(apiFetch).not.toHaveBeenCalled();
    expect(subscribes(ws).at(-1)).toEqual({ type: "subscribe", sources: [wire(JOURNAL)] });
  });

  it("active() sends one active frame per minute while open", () => {
    let now = 0;
    const feed = make({ now: () => now });
    feed.active();
    feed.connect();
    feed.setSources([JOURNAL]);
    const ws = socket();
    feed.active();
    ws.open();
    feed.active();
    feed.active();
    now += 59_999;
    feed.active();
    now += 1;
    feed.active();
    expect(ws.sent.filter((m) => (m as { type: string }).type === "active")).toHaveLength(2);
  });
});
