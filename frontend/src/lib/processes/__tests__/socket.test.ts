import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { goTo } from "@/lib/auth/navigate";
import { BACKOFF_MS } from "@/lib/live-socket";
import {
  ACTIVE_EVERY_MS,
  ProcessSocket,
  type ProcessSocketStatus,
  processesSocketUrl,
  type ServerMessage,
} from "@/lib/processes/socket";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const SERVER = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";
const WATCH = { type: "watch", server_id: SERVER };

let visibility: DocumentVisibilityState;
let statuses: ProcessSocketStatus[];
let onMessage: ReturnType<typeof vi.fn<(m: ServerMessage) => void>>;
let clock: number;
let socket: ProcessSocket | null;

function start(): ProcessSocket {
  socket = new ProcessSocket({ serverId: SERVER, onMessage, onStatus: (s) => statuses.push(s), now: () => clock });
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
  onMessage = vi.fn<(m: ServerMessage) => void>();
  clock = 1_000_000;
  socket = null;
  window.history.pushState({}, "", `/servers/${SERVER}?tab=processes&sort=pid`);
});

afterEach(() => {
  socket?.close();
  vi.mocked(goTo).mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  Reflect.deleteProperty(document, "visibilityState");
});

describe("processesSocketUrl", () => {
  it("uses wss under https and ws otherwise", () => {
    expect(processesSocketUrl({ protocol: "https:", host: "a.example" })).toBe("wss://a.example/api/ws/processes");
    expect(processesSocketUrl({ protocol: "http:", host: "localhost:3000" })).toBe(
      "ws://localhost:3000/api/ws/processes",
    );
  });
});

describe("ProcessSocket", () => {
  it("connects at once and sends watch on open", () => {
    start();
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(latest().url).toBe(`ws://${window.location.host}/api/ws/processes`);
    expect(statuses).toEqual(["connecting"]);
    expect(latest().sent).toEqual([]);
    latest().open();
    expect(statuses).toEqual(["connecting", "live"]);
    expect(latest().sent).toEqual([WATCH]);
  });

  it("reconnects after 1 s then 2 s and watches again on the new socket", () => {
    start();
    latest().open();
    latest().drop(1006);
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
    expect(latest().sent).toEqual([WATCH]);
    expect(statuses.at(-1)).toBe("live");
  });

  it("goes to sign-in on 4401 and never reconnects", () => {
    start();
    latest().open();
    latest().drop(4401);
    expect(statuses.at(-1)).toBe("closed");
    expect(goTo).toHaveBeenCalledWith(
      "/login?next=" + encodeURIComponent(`/servers/${SERVER}?tab=processes&sort=pid`),
    );
    vi.advanceTimersByTime(60_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("sends hold when the document is hidden and watch when it is visible again, reporting no new status", () => {
    start();
    latest().open();
    setVisibility("hidden");
    expect(latest().sent).toEqual([WATCH, { type: "hold" }]);
    expect(latest().closedByClient).toBe(false);
    setVisibility("visible");
    expect(latest().sent).toEqual([WATCH, { type: "hold" }, WATCH]);
    expect(statuses).toEqual(["connecting", "live"]);
  });

  it("sends active at most once per minute, and nothing while not open", () => {
    const s = start();
    s.active();
    latest().open();
    s.active();
    clock += ACTIVE_EVERY_MS - 1;
    s.active();
    const actives = () => latest().sent.filter((m) => (m as { type: string }).type === "active");
    expect(actives()).toHaveLength(1);
    clock += 1;
    s.active();
    expect(actives()).toHaveLength(2);
  });

  it("asks for one process's details", () => {
    const s = start();
    latest().open();
    s.details(412, 98_765);
    expect(latest().sent.at(-1)).toEqual({ type: "details", pid: 412, start: 98_765 });
  });

  it("ignores a message that is not JSON and passes the others on", () => {
    start();
    latest().open();
    latest().receive("not json");
    expect(onMessage).not.toHaveBeenCalled();
    const message = { type: "stopped", reason: "idle" };
    latest().receive(message);
    expect(onMessage).toHaveBeenCalledWith(message);
  });

  it("closes, stops listening to the document and reconnects no more", () => {
    const s = start();
    latest().open();
    latest().drop(1006);
    s.close();
    vi.advanceTimersByTime(60_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
    setVisibility("hidden");
    setVisibility("visible");
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("closes the open socket on close", () => {
    const s = start();
    latest().open();
    s.close();
    expect(latest().closedByClient).toBe(true);
    s.watch();
    expect(latest().sent).toEqual([WATCH]);
  });
});
