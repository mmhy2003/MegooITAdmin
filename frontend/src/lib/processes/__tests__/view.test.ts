import { describe, expect, it } from "vitest";
import type { ProcessRow } from "@/lib/processes/socket";
import {
  DEFAULT_VIEW,
  keyOf,
  parentChain,
  queryOf,
  type SortKey,
  type ViewState,
  viewFrom,
  visibleRows,
} from "@/lib/processes/view";

function proc(pid: number, ppid: number, extra: Partial<ProcessRow> = {}): ProcessRow {
  return {
    pid,
    start: pid * 10,
    started_at: "2026-12-05T10:00:00Z",
    ppid,
    name: `p${pid}`,
    user: "root",
    state: "S",
    threads: 1,
    nice: 0,
    cpu: 0,
    rss: 1024,
    kernel: false,
    cgroup: "/",
    label: null,
    cmdline: `/usr/bin/p${pid}`,
    protected: null,
    ...extra,
  };
}

function view(extra: Partial<ViewState> = {}): ViewState {
  return { ...DEFAULT_VIEW, ...extra };
}

function pids(rows: { row: ProcessRow }[]): number[] {
  return rows.map((r) => r.row.pid);
}

describe("viewFrom and queryOf", () => {
  it("opens sorted by CPU, high to low, with an empty address", () => {
    expect(DEFAULT_VIEW).toEqual({ sort: "cpu", dir: "desc", q: "", tree: false, kernel: false });
    expect(viewFrom(new URLSearchParams(""))).toEqual(DEFAULT_VIEW);
    expect(queryOf(DEFAULT_VIEW)).toBe("");
  });

  it("round-trips every setting", () => {
    const state: ViewState = { sort: "name", dir: "asc", q: "nginx worker", tree: true, kernel: true };
    const query = queryOf(state);
    expect(new URLSearchParams(query).get("sort")).toBe("name");
    expect(new URLSearchParams(query).get("dir")).toBe("asc");
    expect(new URLSearchParams(query).get("q")).toBe("nginx worker");
    expect(new URLSearchParams(query).get("view")).toBe("tree");
    expect(new URLSearchParams(query).get("kernel")).toBe("1");
    expect(viewFrom(new URLSearchParams(query))).toEqual(state);
  });

  it("leaves each default out", () => {
    expect(queryOf(view({ sort: "pid" }))).toBe("sort=pid");
    expect(queryOf(view({ dir: "asc" }))).toBe("dir=asc");
    expect(queryOf(view({ tree: true }))).toBe("view=tree");
  });

  it("ignores values it does not know", () => {
    expect(viewFrom(new URLSearchParams("sort=env&dir=up&view=grid&kernel=yes"))).toEqual(DEFAULT_VIEW);
  });
});

describe("visibleRows sorting", () => {
  const rows = [
    proc(30, 1, {
      name: "b",
      user: "www",
      label: { kind: "unit", name: "nginx.service" },
      cpu: 5,
      rss: 300,
      state: "S",
      threads: 4,
      start: 900,
      cmdline: "/b",
    }),
    proc(10, 1, {
      name: "c",
      user: "alice",
      label: { kind: "container", name: "api" },
      cpu: 50,
      rss: 100,
      state: "R",
      threads: 9,
      start: 100,
      cmdline: "/c",
    }),
    proc(20, 1, {
      name: "a",
      user: "bob",
      label: { kind: "unit", name: "cron.service" },
      cpu: 1,
      rss: 200,
      state: "Z",
      threads: 2,
      start: 500,
      cmdline: "/a",
    }),
  ];
  const ascending: Record<SortKey, number[]> = {
    pid: [10, 20, 30],
    name: [20, 30, 10],
    user: [10, 20, 30],
    label: [10, 20, 30],
    cpu: [20, 30, 10],
    rss: [10, 20, 30],
    state: [10, 30, 20],
    threads: [20, 30, 10],
    started: [10, 20, 30],
    cmdline: [20, 30, 10],
  };

  for (const [key, order] of Object.entries(ascending) as [SortKey, number[]][]) {
    it(`sorts by ${key} in both directions`, () => {
      expect(pids(visibleRows(rows, view({ sort: key, dir: "asc" })))).toEqual(order);
      expect(pids(visibleRows(rows, view({ sort: key, dir: "desc" })))).toEqual([...order].reverse());
    });
  }

  it("breaks a tie by PID, low first, in both directions", () => {
    const tied = [proc(9, 1, { cpu: 3 }), proc(4, 1, { cpu: 3 }), proc(7, 1, { cpu: 3 })];
    expect(pids(visibleRows(tied, view({ dir: "desc" })))).toEqual([4, 7, 9]);
    expect(pids(visibleRows(tied, view({ dir: "asc" })))).toEqual([4, 7, 9]);
  });

  it("puts a process without a CPU figure last in both directions", () => {
    const some = [proc(1, 0, { cpu: null }), proc(2, 0, { cpu: 4 }), proc(3, 0, { cpu: 8 })];
    expect(pids(visibleRows(some, view({ dir: "desc" })))).toEqual([3, 2, 1]);
    expect(pids(visibleRows(some, view({ dir: "asc" })))).toEqual([2, 3, 1]);
  });
});

describe("visibleRows filtering", () => {
  const rows = [
    proc(100, 1, { name: "nginx", label: { kind: "unit", name: "nginx.service" } }),
    proc(200, 1, { name: "node", label: { kind: "container", name: "Billing-API" } }),
    proc(300, 1, { name: "bash", user: "alice", cmdline: "-bash --login" }),
  ];

  it("matches the label name, ignoring case", () => {
    expect(pids(visibleRows(rows, view({ q: "billing" })))).toEqual([200]);
  });

  it("matches the name, the user, the command line and the PID", () => {
    expect(pids(visibleRows(rows, view({ q: "NGINX" })))).toEqual([100]);
    expect(pids(visibleRows(rows, view({ q: "alice" })))).toEqual([300]);
    expect(pids(visibleRows(rows, view({ q: "--login" })))).toEqual([300]);
    expect(pids(visibleRows(rows, view({ q: "200" })))).toEqual([200]);
  });

  it("hides kernel threads unless they are asked for", () => {
    const withKernel = [...rows, proc(2, 0, { name: "kthreadd", kernel: true })];
    expect(pids(visibleRows(withKernel, view({ sort: "pid", dir: "asc" })))).toEqual([100, 200, 300]);
    expect(pids(visibleRows(withKernel, view({ sort: "pid", dir: "asc", kernel: true })))).toEqual([2, 100, 200, 300]);
  });
});

describe("visibleRows as a tree", () => {
  const rows = [
    proc(1, 0, { name: "systemd", cpu: 1 }),
    proc(50, 1, { name: "sshd", cpu: 2 }),
    proc(60, 50, { name: "sshd-session", cpu: 3 }),
    proc(61, 60, { name: "bash", cpu: 0 }),
    proc(70, 1, { name: "nginx", cpu: 9 }),
    proc(71, 70, { name: "nginx-worker", cpu: 4 }),
  ];

  it("nests children under their parent, sorted by the view, with depth from 0", () => {
    const tree = visibleRows(rows, view({ tree: true }));
    expect(tree.map((r) => [r.row.pid, r.depth, r.ancestorOnly])).toEqual([
      [1, 0, false],
      [70, 1, false],
      [71, 2, false],
      [50, 1, false],
      [60, 2, false],
      [61, 3, false],
    ]);
  });

  it("brings the ancestors of a match, marked as ancestors only", () => {
    const tree = visibleRows(rows, view({ tree: true, q: "bash" }));
    expect(tree.map((r) => [r.row.pid, r.depth, r.ancestorOnly])).toEqual([
      [1, 0, true],
      [50, 1, true],
      [60, 2, true],
      [61, 3, false],
    ]);
  });

  it("makes a root of a process whose parent is not in the table", () => {
    const orphans = [proc(80, 999, { cpu: 1 }), proc(81, 80), proc(90, 998, { cpu: 5 })];
    const tree = visibleRows(orphans, view({ tree: true }));
    expect(tree.map((r) => [r.row.pid, r.depth])).toEqual([
      [90, 0],
      [80, 0],
      [81, 1],
    ]);
  });

  it("shows each process of a parent loop once", () => {
    const loop = [proc(5, 6), proc(6, 5)];
    const tree = visibleRows(loop, view({ tree: true, sort: "pid", dir: "asc" }));
    expect(tree.map((r) => [r.row.pid, r.depth])).toEqual([
      [5, 0],
      [6, 1],
    ]);
  });
});

describe("keyOf", () => {
  it("joins the PID and the start time", () => {
    expect(keyOf({ pid: 42, start: 1234 })).toBe("42:1234");
  });
});

describe("parentChain", () => {
  it("lists the parents, nearest first, up to one that is not in the table", () => {
    const rows = [proc(1, 0), proc(50, 1), proc(60, 50), proc(61, 60)];
    expect(parentChain(rows, rows[3]).map((r) => r.pid)).toEqual([60, 50, 1]);
    expect(parentChain(rows, rows[0])).toEqual([]);
  });

  it("stops at a loop", () => {
    const rows = [proc(5, 7), proc(6, 5), proc(7, 6)];
    expect(parentChain(rows, rows[1]).map((r) => r.pid)).toEqual([5, 7]);
  });

  it("stops at a process that is its own parent", () => {
    const rows = [proc(5, 5), proc(6, 5)];
    expect(parentChain(rows, rows[1]).map((r) => r.pid)).toEqual([5]);
  });
});
