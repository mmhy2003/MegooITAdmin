import { apiFetch } from "@/lib/api";
import type { ActionDone } from "@/lib/workloads";

/** What a person may do to one container. */
export type ContainerVerb = "start" | "stop" | "restart";

/** The verbs in the order the menus list them. */
export const CONTAINER_VERBS: readonly ContainerVerb[] = ["start", "stop", "restart"];

/**
 * How each verb is shown: the button that starts and confirms it, and what it does. A group that asks for a reason asks
 * it before the verbs that `needsReason`; a `destructive` verb's button is drawn as a danger.
 */
export const CONTAINER_VERB_TEXTS: Record<
  ContainerVerb,
  { button: string; what: string; needsReason: boolean; destructive: boolean }
> = {
  start: { button: "Start", what: "Starts the container.", needsReason: false, destructive: false },
  stop: { button: "Stop", what: "Stops the container and every process in it.", needsReason: true, destructive: true },
  restart: {
    button: "Restart",
    what: "Stops the container and starts it again.",
    needsReason: false,
    destructive: false,
  },
};

const STOPPED: ReadonlySet<string> = new Set(["exited", "created", "dead"]);

/** Which verbs make sense for a container in Docker's `state`; Restart always does. */
export function containerVerbsAllowed(state: string): Record<ContainerVerb, boolean> {
  return { start: state !== "running", stop: !STOPPED.has(state), restart: true };
}

/** Sends a verb to a container; a refusal throws `ApiError` (409 with its reason, and the protected member if any). */
export function sendContainerAction(
  serverId: string,
  containerId: string,
  body: { verb: ContainerVerb; reason: string | null },
): Promise<ActionDone> {
  return apiFetch<ActionDone>(`/servers/${serverId}/containers/${encodeURIComponent(containerId)}/actions`, { body });
}
