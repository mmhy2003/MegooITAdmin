import type { ProcessRow } from "@/lib/processes/socket";

export type SortKey = "pid" | "name" | "user" | "label" | "cpu" | "rss" | "state" | "threads" | "started" | "cmdline";
export type ViewState = { sort: SortKey; dir: "asc" | "desc"; q: string; tree: boolean; kernel: boolean };
/** A row as the table draws it: `ancestorOnly` when it is shown only because a descendant matches the filter. */
export type ViewRow = { row: ProcessRow; depth: number; ancestorOnly: boolean };

export const DEFAULT_VIEW: ViewState = { sort: "cpu", dir: "desc", q: "", tree: false, kernel: false };

const SORT_KEYS: readonly SortKey[] = ["pid", "name", "user", "label", "cpu", "rss", "state", "threads", "started", "cmdline"];

/** The view an address asks for; anything it does not know is the default. */
export function viewFrom(params: URLSearchParams): ViewState {
  const sort = params.get("sort");
  const dir = params.get("dir");
  return {
    sort: SORT_KEYS.includes(sort as SortKey) ? (sort as SortKey) : DEFAULT_VIEW.sort,
    dir: dir === "asc" || dir === "desc" ? dir : DEFAULT_VIEW.dir,
    q: params.get("q") ?? "",
    tree: params.get("view") === "tree",
    kernel: params.get("kernel") === "1",
  };
}

/** The address of a view, without a leading "?": every default is left out, so the default view is "". */
export function queryOf(view: ViewState): string {
  const params = new URLSearchParams();
  if (view.sort !== DEFAULT_VIEW.sort) params.set("sort", view.sort);
  if (view.dir !== DEFAULT_VIEW.dir) params.set("dir", view.dir);
  if (view.q !== "") params.set("q", view.q);
  if (view.tree) params.set("view", "tree");
  if (view.kernel) params.set("kernel", "1");
  return params.toString();
}

export function keyOf(r: { pid: number; start: number }): string {
  return `${r.pid}:${r.start}`;
}

/** The value a column sorts by; null sorts last in both directions. */
function sortValue(row: ProcessRow, key: SortKey): string | number | null {
  switch (key) {
    case "label":
      return row.label?.name ?? null;
    case "started":
      return row.start;
    default:
      return row[key];
  }
}

function comparer(view: ViewState): (a: ProcessRow, b: ProcessRow) => number {
  const sign = view.dir === "asc" ? 1 : -1;
  return (a, b) => {
    const x = sortValue(a, view.sort);
    const y = sortValue(b, view.sort);
    if (x === null || y === null) {
      if (x !== y) return x === null ? 1 : -1;
    } else {
      const order = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      if (order !== 0) return order * sign;
    }
    return a.pid - b.pid;
  };
}

function matcher(q: string): (row: ProcessRow) => boolean {
  const needle = q.trim().toLowerCase();
  if (needle === "") return () => true;
  return (row) =>
    [row.name, row.user, row.label?.name ?? "", row.cmdline, String(row.pid)].some((text) =>
      text.toLowerCase().includes(needle),
    );
}

/** The rows the table shows, in order: filtered, sorted, and in a tree when the view asks for one. */
export function visibleRows(rows: ProcessRow[], view: ViewState): ViewRow[] {
  const shown = view.kernel ? rows : rows.filter((row) => !row.kernel);
  const matches = matcher(view.q);
  const compare = comparer(view);
  if (!view.tree) {
    return shown
      .filter(matches)
      .sort(compare)
      .map((row) => ({ row, depth: 0, ancestorOnly: false }));
  }

  const byPid = new Map(shown.map((row) => [row.pid, row]));
  const included = new Map<number, boolean>(); // pid -> ancestor only
  for (const row of shown) {
    if (!matches(row)) continue;
    included.set(row.pid, false);
    for (const parent of parentChain(shown, row, byPid)) {
      if (included.has(parent.pid)) break;
      included.set(parent.pid, true);
    }
  }

  const children = new Map<number, ProcessRow[]>();
  const roots: ProcessRow[] = [];
  for (const pid of included.keys()) {
    const row = byPid.get(pid)!;
    if (row.ppid !== row.pid && included.has(row.ppid)) {
      children.set(row.ppid, [...(children.get(row.ppid) ?? []), row]);
    } else {
      roots.push(row);
    }
  }

  const out: ViewRow[] = [];
  const placed = new Set<number>();
  const place = (row: ProcessRow, depth: number) => {
    if (placed.has(row.pid)) return;
    placed.add(row.pid);
    out.push({ row, depth, ancestorOnly: included.get(row.pid)! });
    for (const child of (children.get(row.pid) ?? []).sort(compare)) place(child, depth + 1);
  };
  for (const root of roots.sort(compare)) place(root, 0);
  // A parent loop has no root: its lowest-sorted process starts it.
  for (const row of [...included.keys()].map((pid) => byPid.get(pid)!).sort(compare)) place(row, 0);
  return out;
}

/** The parents of a process, nearest first; it stops at a parent missing from the table or at a loop. */
export function parentChain(
  rows: ProcessRow[],
  row: ProcessRow,
  byPid: Map<number, ProcessRow> = new Map(rows.map((r) => [r.pid, r])),
): ProcessRow[] {
  const chain: ProcessRow[] = [];
  const seen = new Set([row.pid]);
  let parent = byPid.get(row.ppid);
  while (parent !== undefined && !seen.has(parent.pid)) {
    seen.add(parent.pid);
    chain.push(parent);
    parent = byPid.get(parent.ppid);
  }
  return chain;
}
