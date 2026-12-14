import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { goTo } from "@/lib/auth/navigate";
import { type InboxMessage, InboxSocket, type InboxStatus, inboxSocketUrl } from "@/lib/inbox/socket";
import { BACKOFF_MS } from "@/lib/live-socket";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

let visibility: DocumentVisibilityState;
let statuses: InboxStatus[];
let messages: InboxMessage[];
let socket: InboxSocket | null;

function start(): InboxSocket {
  socket = new InboxSocket({ onMessage: (m) => messages.push(m), onStatus: (s) => statuses.push(s) });
  return socket;
}

function latest(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

function setVisibility(state: DocumentVisibilityState) {
  visibility = state;
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  installFakeWebSocket();
  visibility = "visible";
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
  statuses = [];
  messages = [];
  socket = null;
  window.history.pushState({}, "", "/servers?group=g1");
});

afterEach(() => {
  socket?.close();
  vi.mocked(goTo).mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  Reflect.deleteProperty(document, "visibilityState");
});

describe("inboxSocketUrl", () => {
  it("uses wss under https and ws otherwise", () => {
    expect(inboxSocketUrl({ protocol: "https:", host: "a.example" })).toBe("wss://a.example/api/ws/approvals");
    expect(inboxSocketUrl({ protocol: "http:", host: "localhost:3000" })).toBe(
      "ws://localhost:3000/api/ws/approvals",
    );
  });
});

describe("InboxSocket", () => {
  it("connects at once while the tab is visible", () => {
    start();
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(latest().url).toBe(`ws://${window.location.host}/api/ws/approvals`);
    expect(statuses).toEqual(["connecting"]);
    latest().open();
    expect(statuses).toEqual(["connecting", "live"]);
    expect(latest().sent).toEqual([]);
  });

  it("waits for the tab to show when it starts hidden", () => {
    visibility = "hidden";
    start();
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(statuses).toEqual(["paused"]);
    setVisibility("visible");
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("passes an inbox message on and skips a frame that is not JSON", () => {
    start();
    latest().open();
    latest().receive("not json");
    latest().receive({ type: "inbox", count: 2, stamp: "a" });
    expect(messages).toEqual([{ type: "inbox", count: 2, stamp: "a" }]);
  });

  it("reconnects after each wait of BACKOFF_MS", () => {
    start();
    latest().open();
    latest().drop(1011);
    expect(statuses.at(-1)).toBe("reconnecting");
    vi.advanceTimersByTime(BACKOFF_MS[0] - 1);
    expect(FakeWebSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(2);
    latest().drop(1006);
    vi.advanceTimersByTime(BACKOFF_MS[1] - 1);
    expect(FakeWebSocket.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(3);
    latest().open();
    expect(statuses.at(-1)).toBe("live");
  });

  it("closes while the tab is hidden and connects again when it shows", () => {
    start();
    const first = latest();
    first.open();
    setVisibility("hidden");
    expect(first.closedByClient).toBe(true);
    expect(statuses.at(-1)).toBe("paused");
    vi.advanceTimersByTime(BACKOFF_MS[BACKOFF_MS.length - 1]);
    expect(FakeWebSocket.instances).toHaveLength(1);
    setVisibility("visible");
    expect(FakeWebSocket.instances).toHaveLength(2);
    latest().open();
    expect(statuses.at(-1)).toBe("live");
  });

  it("cancels a waiting reconnect while hidden", () => {
    start();
    latest().drop(1006);
    setVisibility("hidden");
    vi.advanceTimersByTime(BACKOFF_MS[BACKOFF_MS.length - 1]);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("sends a signed-out person to sign-in on 4401 and does not reconnect", () => {
    start();
    latest().open();
    latest().drop(4401);
    expect(goTo).toHaveBeenCalledWith("/login?next=" + encodeURIComponent("/servers?group=g1"));
    expect(statuses.at(-1)).toBe("paused");
    vi.advanceTimersByTime(BACKOFF_MS[BACKOFF_MS.length - 1]);
    setVisibility("hidden");
    setVisibility("visible");
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("is final once closed", () => {
    const s = start();
    latest().open();
    s.close();
    expect(latest().closedByClient).toBe(true);
    vi.advanceTimersByTime(BACKOFF_MS[BACKOFF_MS.length - 1]);
    setVisibility("hidden");
    setVisibility("visible");
    expect(FakeWebSocket.instances).toHaveLength(1);
  });
});
