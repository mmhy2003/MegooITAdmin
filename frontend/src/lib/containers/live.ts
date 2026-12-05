import { apiFetch } from "@/lib/api";
import type { Container } from "@/lib/checks";
import type { ListingStatus } from "@/lib/workloads";

// What /api/servers/{id}/containers/live answers: the server's containers as the logs worker listed them, with the CPU
// time each has used so far and its memory, and what the Containers tab draws from it.
export type LiveContainer = {
  container_id: string;
  name: string;
  image: string;
  compose_project: string | null;
  compose_service: string | null;
  state: string;
  status: string;
  /** CPU time used since the container started, in microseconds; null when the server does not say. */
  cpu_usec: number | null;
  memory_bytes: number | null;
};
export type LiveAnswer = {
  status: ListingStatus;
  read_at: string | null;
  /** The server's monotonic clock when it listed, in seconds: CPU is measured between two answers on it. */
  clock: number | null;
  /** The group's "Require a reason": Stop then needs one. */
  require_reason: boolean;
  containers: LiveContainer[];
};
/** One row of the tab: `cpu` is the share of one core (100 = one core busy), null when it is not known. */
export type LiveRow = Omit<LiveContainer, "cpu_usec"> & { cpu: number | null };

/** Lists a server's containers with their numbers; an automatic re-read, so it never keeps an idle session alive. */
export function readLive(serverId: string): Promise<LiveAnswer> {
  return apiFetch(`/servers/${serverId}/containers/live`, { background: true });
}

/**
 * Each container's CPU between two answers, one decimal, one core being 100. A container gets null when either answer
 * lacks its CPU time, the earlier answer was not ok, the clock did not advance or its CPU time went down (it was
 * restarted). An answer that is not ok gives no container at all.
 */
export function cpuBetween(previous: LiveAnswer | null, next: LiveAnswer): Map<string, number | null> {
  const cpu = new Map<string, number | null>();
  if (next.status !== "ok") return cpu;
  const before = new Map<string, number | null>();
  const elapsed =
    previous?.status === "ok" && previous.clock !== null && next.clock !== null ? next.clock - previous.clock : 0;
  if (previous && elapsed > 0) {
    for (const item of previous.containers) before.set(item.container_id, item.cpu_usec);
  }
  for (const item of next.containers) {
    const was = before.get(item.container_id) ?? null;
    const now = item.cpu_usec;
    cpu.set(
      item.container_id,
      was === null || now === null || now < was ? null : Math.round(((now - was) / (elapsed * 1e6)) * 1000) / 10,
    );
  }
  return cpu;
}

function rowOf(item: Omit<LiveRow, "cpu" | "memory_bytes">, cpu: number | null, memory: number | null): LiveRow {
  return {
    container_id: item.container_id,
    name: item.name,
    image: item.image,
    compose_project: item.compose_project,
    compose_service: item.compose_service,
    state: item.state,
    status: item.status,
    cpu,
    memory_bytes: memory,
  };
}

/** The rows to draw: an ok answer's containers with their CPU, else the stored list without CPU and memory. */
export function liveRows(
  stored: Container[],
  answer: LiveAnswer | null,
  cpu: Map<string, number | null>,
): { rows: LiveRow[]; live: boolean } {
  if (answer?.status === "ok") {
    const rows = answer.containers.map((item) => rowOf(item, cpu.get(item.container_id) ?? null, item.memory_bytes));
    return { rows, live: true };
  }
  return { rows: stored.map((item) => rowOf(item, null, null)), live: false };
}
