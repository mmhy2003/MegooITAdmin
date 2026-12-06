import { describe, expect, it } from "vitest";
import type { Unit, UnitState } from "@/lib/units/listing";
import {
  DEFAULT_UNIT_VIEW,
  shownFirst,
  unitQueryOf,
  unitViewFrom,
  type UnitView,
  visibleUnits,
} from "@/lib/units/view";

function unit(name: string, fields: Partial<Unit> = {}): Unit {
  return {
    unit: name,
    description: "",
    state: "running",
    sub: "running",
    enabled: "enabled",
    memory_bytes: null,
    since: null,
    main_pid: null,
    ...fields,
  };
}

const names = (units: Unit[]) => units.map((u) => u.unit);
const view = (fields: Partial<UnitView> = {}): UnitView => ({ ...DEFAULT_UNIT_VIEW, ...fields });

describe("unitViewFrom and unitQueryOf", () => {
  it("round-trip a view", () => {
    const query = "q=ng&stopped=1&sort=memory&dir=desc&unit=nginx.service";
    const parsed = unitViewFrom(new URLSearchParams(query));
    expect(parsed).toEqual({ q: "ng", stopped: true, sort: "memory", dir: "desc", unit: "nginx.service" });
    expect(unitQueryOf(parsed)).toBe(query);
  });

  it("leave every default out", () => {
    expect(unitQueryOf(DEFAULT_UNIT_VIEW)).toBe("");
    expect(unitViewFrom(new URLSearchParams(""))).toEqual(DEFAULT_UNIT_VIEW);
  });

  it("fall back to the default for values they do not know", () => {
    const parsed = unitViewFrom(new URLSearchParams("sort=pid&dir=up&stopped=yes&unit="));
    expect(parsed).toEqual(DEFAULT_UNIT_VIEW);
  });
});

describe("shownFirst", () => {
  it("is true for units that run or change, and false for the rest", () => {
    const shown: Record<UnitState, boolean> = {
      running: true,
      failed: true,
      activating: true,
      deactivating: true,
      reloading: true,
      active: false,
      inactive: false,
      unknown: false,
    };
    for (const [state, expected] of Object.entries(shown)) {
      expect(shownFirst(unit("a.service", { state: state as UnitState }))).toBe(expected);
    }
  });
});

describe("visibleUnits", () => {
  const units = [
    unit("a-running.service"),
    unit("b-failed.service", { state: "failed" }),
    unit("c-activating.service", { state: "activating" }),
    unit("d-deactivating.service", { state: "deactivating" }),
    unit("e-reloading.service", { state: "reloading" }),
    unit("f-inactive.service", { state: "inactive" }),
    unit("g-active.service", { state: "active" }),
    unit("h-unknown.service", { state: "unknown" }),
  ];

  it("shows running, failed and changing units at first", () => {
    expect(names(visibleUnits(units, view()))).toEqual([
      "b-failed.service",
      "a-running.service",
      "c-activating.service",
      "d-deactivating.service",
      "e-reloading.service",
    ]);
  });

  it("shows every unit with stopped", () => {
    expect(visibleUnits(units, view({ stopped: true }))).toHaveLength(units.length);
  });

  it("matches the filter on the name and the description, ignoring case", () => {
    const some = [
      unit("nginx.service", { description: "A web server" }),
      unit("ssh.service", { description: "OpenBSD Secure Shell server" }),
      unit("cron.service", { description: "Regular background program daemon" }),
    ];
    expect(names(visibleUnits(some, view({ q: "NG" })))).toEqual(["nginx.service"]);
    expect(names(visibleUnits(some, view({ q: " secure " })))).toEqual(["ssh.service"]);
  });

  it("puts failed units first, then sorts by name; desc reverses the names", () => {
    const some = [unit("b.service"), unit("c.service", { state: "failed" }), unit("a.service")];
    expect(names(visibleUnits(some, view()))).toEqual(["c.service", "a.service", "b.service"]);
    expect(names(visibleUnits(some, view({ dir: "desc" })))).toEqual(["c.service", "b.service", "a.service"]);
  });

  it("sorts by memory with an unknown memory last in both directions", () => {
    const some = [
      unit("a.service", { memory_bytes: null }),
      unit("b.service", { memory_bytes: 300 }),
      unit("c.service", { memory_bytes: 100 }),
    ];
    expect(names(visibleUnits(some, view({ sort: "memory" })))).toEqual(["c.service", "b.service", "a.service"]);
    expect(names(visibleUnits(some, view({ sort: "memory", dir: "desc" })))).toEqual([
      "b.service",
      "c.service",
      "a.service",
    ]);
  });

  it("sorts by since with an unknown time last in both directions", () => {
    const some = [
      unit("a.service", { since: "2026-12-05T10:00:00Z" }),
      unit("b.service", { since: null }),
      unit("c.service", { since: "2026-12-04T10:00:00Z" }),
    ];
    expect(names(visibleUnits(some, view({ sort: "since" })))).toEqual(["c.service", "a.service", "b.service"]);
    expect(names(visibleUnits(some, view({ sort: "since", dir: "desc" })))).toEqual([
      "a.service",
      "c.service",
      "b.service",
    ]);
  });

  it("sorts by state and by enabled, then by name", () => {
    const some = [
      unit("a.service", { state: "running", enabled: "static" }),
      unit("b.service", { state: "failed", enabled: "disabled" }),
      unit("c.service", { state: "activating", enabled: "enabled" }),
    ];
    expect(names(visibleUnits(some, view({ sort: "state" })))).toEqual(["c.service", "b.service", "a.service"]);
    expect(names(visibleUnits(some, view({ sort: "enabled" })))).toEqual(["b.service", "c.service", "a.service"]);
  });
});
