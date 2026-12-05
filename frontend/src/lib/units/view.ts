import type { Unit, UnitState } from "@/lib/units/listing";

export type UnitSortKey = "unit" | "state" | "enabled" | "memory" | "since";
export type UnitView = { q: string; stopped: boolean; sort: UnitSortKey; dir: "asc" | "desc"; unit: string | null };

export const DEFAULT_UNIT_VIEW: UnitView = { q: "", stopped: false, sort: "unit", dir: "asc", unit: null };

const SORT_KEYS: readonly UnitSortKey[] = ["unit", "state", "enabled", "memory", "since"];

/** The states shown before "Show stopped units" is on: units that run, failed or are changing. */
const SHOWN_FIRST: ReadonlySet<UnitState> = new Set(["running", "failed", "activating", "deactivating", "reloading"]);

/** The view an address asks for; anything it does not know is the default. */
export function unitViewFrom(params: URLSearchParams): UnitView {
  const sort = params.get("sort");
  const dir = params.get("dir");
  return {
    q: params.get("q") ?? "",
    stopped: params.get("stopped") === "1",
    sort: SORT_KEYS.includes(sort as UnitSortKey) ? (sort as UnitSortKey) : DEFAULT_UNIT_VIEW.sort,
    dir: dir === "asc" || dir === "desc" ? dir : DEFAULT_UNIT_VIEW.dir,
    unit: params.get("unit") || null,
  };
}

/** The address of a view, without a leading "?": every default is left out, so the default view is "". */
export function unitQueryOf(view: UnitView): string {
  const params = new URLSearchParams();
  if (view.q !== "") params.set("q", view.q);
  if (view.stopped) params.set("stopped", "1");
  if (view.sort !== DEFAULT_UNIT_VIEW.sort) params.set("sort", view.sort);
  if (view.dir !== DEFAULT_UNIT_VIEW.dir) params.set("dir", view.dir);
  if (view.unit !== null) params.set("unit", view.unit);
  return params.toString();
}

/** Whether a unit is shown before "Show stopped units" is on. */
export function shownFirst(unit: Unit): boolean {
  return SHOWN_FIRST.has(unit.state);
}

/** The value a column sorts by; null sorts last in both directions. */
function sortValue(unit: Unit, key: UnitSortKey): string | number | null {
  switch (key) {
    case "memory":
      return unit.memory_bytes;
    case "since":
      return unit.since === null ? null : Date.parse(unit.since);
    default:
      return unit[key];
  }
}

function comparer(view: UnitView): (a: Unit, b: Unit) => number {
  const sign = view.dir === "asc" ? 1 : -1;
  return (a, b) => {
    // Sorted by name, a failed unit comes first whatever the direction.
    if (view.sort === "unit" && (a.state === "failed") !== (b.state === "failed")) {
      return a.state === "failed" ? -1 : 1;
    }
    const x = sortValue(a, view.sort);
    const y = sortValue(b, view.sort);
    if (x === null || y === null) {
      if (x !== y) return x === null ? 1 : -1;
    } else {
      const order = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      if (order !== 0) return order * sign;
    }
    return a.unit.localeCompare(b.unit);
  };
}

/** The units the table shows, in order: the stopped ones only with `stopped`, filtered on name and description. */
export function visibleUnits(units: Unit[], view: UnitView): Unit[] {
  const needle = view.q.trim().toLowerCase();
  return units
    .filter((unit) => view.stopped || shownFirst(unit))
    .filter(
      (unit) =>
        needle === "" || unit.unit.toLowerCase().includes(needle) || unit.description.toLowerCase().includes(needle),
    )
    .sort(comparer(view));
}
