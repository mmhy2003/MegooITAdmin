import { describe, expect, it, vi } from "vitest";
import type { ProcessRow, ServerMessage } from "@/lib/processes/socket";
import { ProcessStore } from "@/lib/processes/store";

const SERVER = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";

function row(pid: number, extra: Partial<ProcessRow> = {}): ProcessRow {
  return {
    pid,
    start: pid * 100,
    started_at: "2026-12-05T10:00:00Z",
    ppid: 1,
    name: `proc${pid}`,
    user: "root",
    state: "S",
    threads: 1,
    nice: 0,
    cpu: null,
    rss: 1024,
    kernel: false,
    cgroup: "/system.slice/nginx.service",
    label: { kind: "unit", name: "nginx.service" },
    cmdline: `/usr/bin/proc${pid}`,
    protected: null,
    ...extra,
  };
}

function watching(processes: ProcessRow[], extra: Partial<Extract<ServerMessage, { type: "watching" }>> = {}) {
  return {
    type: "watching",
    server_id: SERVER,
    time: "2026-12-05T10:00:00Z",
    ctl: 2,
    hidden: false,
    require_reason: true,
    truncated: false,
    memory_total: 8_000_000,
    processes,
    ...extra,
  } satisfies ServerMessage;
}

function changes(
  changed: Extract<ServerMessage, { type: "changes" }>["changed"],
  gone: { pid: number; start: number }[] = [],
  time = "2026-12-05T10:00:02Z",
) {
  return { type: "changes", time, changed, gone, truncated: false } satisfies ServerMessage;
}

function setup() {
  const queue: (() => void)[] = [];
  const store = new ProcessStore({ frame: (cb) => queue.push(cb) });
  const flush = () => {
    for (const cb of queue.splice(0)) cb();
  };
  return { store, queue, flush };
}

function byPid(store: ProcessStore) {
  return Object.fromEntries(store.snapshot().rows.map((r) => [`${r.pid}:${r.start}`, r]));
}

describe("ProcessStore", () => {
  it("takes the whole table from watching, then merges changes into it", () => {
    const { store, flush } = setup();
    store.handle(watching([row(1), row(2)]));
    flush();
    let snap = store.snapshot();
    expect(snap.rows.map((r) => r.pid)).toEqual([1, 2]);
    expect(snap).toMatchObject({
      time: "2026-12-05T10:00:00Z",
      ctl: 2,
      hidden: false,
      requireReason: true,
      truncated: false,
      memoryTotal: 8_000_000,
      paused: false,
    });

    store.handle(changes([{ pid: 2, start: 200, cpu: 12.5, rss: 4096 }, row(3)], [{ pid: 1, start: 100 }]));
    flush();
    snap = store.snapshot();
    expect(Object.keys(byPid(store)).sort()).toEqual(["2:200", "3:300"]);
    expect(byPid(store)["2:200"]).toEqual({ ...row(2), cpu: 12.5, rss: 4096 });
    expect(snap.time).toBe("2026-12-05T10:00:02Z");
  });

  it("treats a reused PID with a new start as a new row, and the old one as gone", () => {
    const { store, flush } = setup();
    store.handle(watching([row(7)]));
    store.handle(changes([row(7, { start: 999, name: "fresh" })], [{ pid: 7, start: 700 }]));
    flush();
    expect(store.snapshot().rows).toEqual([row(7, { start: 999, name: "fresh" })]);
  });

  it("ignores a change for a process it does not know that is not a whole row", () => {
    const { store, flush } = setup();
    store.handle(watching([row(1)]));
    store.handle(changes([{ pid: 9, start: 900, cpu: 3 }]));
    flush();
    expect(store.snapshot().rows.map((r) => r.pid)).toEqual([1]);
  });

  it("keeps the rows while paused and shows the latest on resume", () => {
    const { store, flush } = setup();
    store.handle(watching([row(1), row(2)]));
    flush();
    store.pause();
    flush();
    const frozen = store.snapshot().rows;
    expect(store.snapshot().paused).toBe(true);
    store.handle(changes([{ pid: 1, start: 100, cpu: 50 }, row(3)], [{ pid: 2, start: 200 }]));
    flush();
    expect(store.snapshot().rows).toBe(frozen);
    expect(store.snapshot().time).toBe("2026-12-05T10:00:02Z");
    store.resume();
    flush();
    expect(store.snapshot().paused).toBe(false);
    expect(Object.keys(byPid(store)).sort()).toEqual(["1:100", "3:300"]);
    expect(byPid(store)["1:100"].cpu).toBe(50);
  });

  it("notifies once for two messages in a frame and keeps the same snapshot until the flush", () => {
    const { store, queue, flush } = setup();
    const listener = vi.fn();
    store.subscribe(listener);
    const before = store.snapshot();
    store.handle(watching([row(1)]));
    store.handle(changes([{ pid: 1, start: 100, cpu: 1 }]));
    expect(queue).toHaveLength(1);
    expect(store.snapshot()).toBe(before);
    flush();
    expect(listener).toHaveBeenCalledTimes(1);
    const after = store.snapshot();
    expect(after).not.toBe(before);
    expect(after.version).toBe(before.version + 1);
    expect(store.snapshot()).toBe(after);
  });

  it("copies a process whose details were asked for to ended when it goes", () => {
    const { store, flush } = setup();
    store.handle(watching([row(1), row(2)]));
    store.askDetails(1, 100);
    store.handle(changes([{ pid: 1, start: 100, cpu: 9 }]));
    store.handle(changes([], [{ pid: 1, start: 100 }, { pid: 2, start: 200 }]));
    flush();
    const snap = store.snapshot();
    expect(snap.rows).toEqual([]);
    expect(snap.ended).toEqual({ "1:100": { ...row(1), cpu: 9 } });
  });

  it("copies the selected process to ended when it goes, though no details were asked for", () => {
    const { store, flush } = setup();
    store.handle(watching([row(1), row(2)], { ctl: 1 }));
    store.select("1:100");
    store.handle(changes([], [{ pid: 1, start: 100 }, { pid: 2, start: 200 }]));
    flush();
    expect(store.snapshot().ended).toEqual({ "1:100": row(1) });
  });

  it("keeps only the selected process's details and ended row when the selection changes", () => {
    const { store, flush } = setup();
    store.handle(watching([row(1), row(2), row(3)]));
    store.select("1:100");
    store.askDetails(1, 100);
    store.handle(changes([], [{ pid: 1, start: 100 }]));
    store.select("2:200");
    store.askDetails(2, 200);
    flush();
    expect(store.snapshot().ended).toEqual({});
    expect(store.snapshot().details).toEqual({ "2:200": { state: "loading" } });

    store.select(null);
    flush();
    expect(store.snapshot().details).toEqual({});
    expect(store.snapshot().ended).toEqual({});
  });

  it("moves details from loading to ok or failed", () => {
    const { store, flush } = setup();
    store.handle(watching([row(1), row(2)]));
    store.askDetails(1, 100);
    store.askDetails(2, 200);
    flush();
    expect(store.snapshot().details).toEqual({ "1:100": { state: "loading" }, "2:200": { state: "loading" } });
    store.handle({
      type: "details",
      pid: 1,
      start: 100,
      ports: [{ address: "0.0.0.0", port: 80 }],
      files: 12,
      read_at: "2026-12-05T10:00:03Z",
    });
    store.handle({ type: "details_failed", pid: 2, start: 200, reason: "gone" });
    flush();
    expect(store.snapshot().details).toEqual({
      "1:100": { state: "ok", ports: [{ address: "0.0.0.0", port: 80 }], files: 12, readAt: "2026-12-05T10:00:03Z" },
      "2:200": { state: "failed", reason: "gone" },
    });
  });

  it("sets stopped and refused, and a later watching clears them", () => {
    const { store, flush } = setup();
    store.handle({ type: "refused", reason: "forbidden" });
    store.handle({ type: "stopped", reason: "idle" });
    flush();
    expect(store.snapshot()).toMatchObject({ refused: "forbidden", stopped: "idle" });
    store.handle(watching([row(1)]));
    flush();
    expect(store.snapshot()).toMatchObject({ refused: null, stopped: null });
  });

  it("reports the socket's status", () => {
    const { store, flush } = setup();
    expect(store.snapshot().socket).toBe("connecting");
    store.socketStatus("live");
    flush();
    expect(store.snapshot().socket).toBe("live");
  });

  it("notifies no more after dispose", () => {
    const { store, flush } = setup();
    const listener = vi.fn();
    store.subscribe(listener);
    store.handle(watching([row(1)]));
    store.dispose();
    flush();
    store.handle(changes([{ pid: 1, start: 100, cpu: 1 }]));
    flush();
    expect(listener).not.toHaveBeenCalled();
  });
});
