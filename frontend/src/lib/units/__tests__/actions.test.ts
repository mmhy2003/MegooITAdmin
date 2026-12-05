import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/api";
import { sendUnitAction, UNIT_VERB_TEXTS, UNIT_VERBS, unitVerbsAllowed } from "@/lib/units/actions";
import type { Unit, UnitState } from "@/lib/units/listing";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function unit(state: UnitState, enabled = "enabled"): Unit {
  return {
    unit: "nginx.service",
    description: "",
    state,
    sub: "",
    enabled,
    memory_bytes: null,
    since: null,
    main_pid: null,
  };
}

describe("UNIT_VERBS and UNIT_VERB_TEXTS", () => {
  it("list the six verbs; Stop and Disable need a reason and only Stop is destructive", () => {
    expect(UNIT_VERBS).toEqual(["start", "stop", "restart", "reload", "enable", "disable"]);
    expect(UNIT_VERBS.filter((v) => UNIT_VERB_TEXTS[v].needsReason)).toEqual(["stop", "disable"]);
    expect(UNIT_VERBS.filter((v) => UNIT_VERB_TEXTS[v].destructive)).toEqual(["stop"]);
    expect(UNIT_VERBS.map((v) => UNIT_VERB_TEXTS[v].button)).toEqual([
      "Start",
      "Stop",
      "Restart",
      "Reload",
      "Enable",
      "Disable",
    ]);
    expect(UNIT_VERB_TEXTS.stop.what).toBe("Stops the unit and every process in it.");
    expect(UNIT_VERB_TEXTS.enable.what).toBe("Starts the unit at every boot. It does not start it now.");
  });
});

describe("unitVerbsAllowed", () => {
  it("disables Start while the unit is up", () => {
    for (const state of ["running", "active", "activating", "reloading"] as const) {
      expect(unitVerbsAllowed(unit(state)).start).toBe(false);
    }
    for (const state of ["inactive", "failed", "deactivating", "unknown"] as const) {
      expect(unitVerbsAllowed(unit(state)).start).toBe(true);
    }
  });

  it("disables Stop and Reload while the unit is inactive or failed", () => {
    for (const state of ["inactive", "failed"] as const) {
      expect(unitVerbsAllowed(unit(state))).toMatchObject({ stop: false, reload: false });
    }
    for (const state of ["running", "active", "activating", "deactivating", "reloading", "unknown"] as const) {
      expect(unitVerbsAllowed(unit(state))).toMatchObject({ stop: true, reload: true });
    }
  });

  it("always allows Restart", () => {
    for (const state of ["running", "inactive", "failed", "unknown"] as const) {
      expect(unitVerbsAllowed(unit(state)).restart).toBe(true);
    }
  });

  it("disables Enable on enabled, static and masked units, and Disable on static and masked ones", () => {
    const of = (enabled: string) => {
      const allowed = unitVerbsAllowed(unit("running", enabled));
      return [allowed.enable, allowed.disable];
    };
    expect(of("enabled")).toEqual([false, true]);
    expect(of("static")).toEqual([false, false]);
    expect(of("masked")).toEqual([false, false]);
    expect(of("disabled")).toEqual([true, true]);
    expect(of("")).toEqual([true, true]);
  });
});

describe("sendUnitAction", () => {
  it("posts the verb and the reason to the unit's encoded address", async () => {
    const done = { name: "getty@tty1.service", verb: "restart", at: "2026-12-05T14:02:41Z" };
    vi.mocked(apiFetch).mockResolvedValue(done);
    await expect(
      sendUnitAction("s1", "getty@tty1.service", { verb: "restart", reason: "stuck" }),
    ).resolves.toEqual(done);
    expect(apiFetch).toHaveBeenCalledWith("/servers/s1/units/getty%40tty1.service/actions", {
      body: { verb: "restart", reason: "stuck" },
    });
  });
});
