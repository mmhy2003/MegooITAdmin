import { apiFetch } from "@/lib/api";
import type { Unit } from "@/lib/units/listing";
import type { ActionDone } from "@/lib/workloads";

/** What a person may do to one unit. */
export type UnitVerb = "start" | "stop" | "restart" | "reload" | "enable" | "disable";

/** The verbs in the order the menus list them. */
export const UNIT_VERBS: readonly UnitVerb[] = ["start", "stop", "restart", "reload", "enable", "disable"];

/**
 * How each verb is shown: the button that starts and confirms it, and what it does. A group that asks for a reason asks
 * it before the verbs that `needsReason`; a `destructive` verb's button is drawn as a danger.
 */
export const UNIT_VERB_TEXTS: Record<
  UnitVerb,
  { button: string; what: string; needsReason: boolean; destructive: boolean }
> = {
  start: { button: "Start", what: "Starts the unit now.", needsReason: false, destructive: false },
  stop: { button: "Stop", what: "Stops the unit and every process in it.", needsReason: true, destructive: true },
  restart: { button: "Restart", what: "Stops the unit and starts it again.", needsReason: false, destructive: false },
  reload: {
    button: "Reload",
    what: "Asks the unit to read its settings again without stopping.",
    needsReason: false,
    destructive: false,
  },
  enable: {
    button: "Enable",
    what: "Starts the unit at every boot. It does not start it now.",
    needsReason: false,
    destructive: false,
  },
  disable: {
    button: "Disable",
    what: "Stops starting the unit at boot. It does not stop it now.",
    needsReason: true,
    destructive: false,
  },
};

const UP: ReadonlySet<string> = new Set(["running", "active", "activating", "reloading"]);
const DOWN: ReadonlySet<string> = new Set(["inactive", "failed"]);

/** Which verbs make sense for a unit in its state; Restart always does. */
export function unitVerbsAllowed(unit: Unit): Record<UnitVerb, boolean> {
  const up = UP.has(unit.state);
  const down = DOWN.has(unit.state);
  return {
    start: !up,
    stop: !down,
    restart: true,
    reload: !down,
    enable: !["enabled", "static", "masked"].includes(unit.enabled),
    disable: !["static", "masked"].includes(unit.enabled),
  };
}

/** Sends a verb to a unit; a refusal throws `ApiError` (409 with its reason, and the protected member if any). */
export function sendUnitAction(
  serverId: string,
  unit: string,
  body: { verb: UnitVerb; reason: string | null },
): Promise<ActionDone> {
  return apiFetch<ActionDone>(`/servers/${serverId}/units/${encodeURIComponent(unit)}/actions`, { body });
}
