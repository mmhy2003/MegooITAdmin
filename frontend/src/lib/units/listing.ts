import { apiFetch } from "@/lib/api";
import type { ListingStatus } from "@/lib/workloads";

// What /api/servers/{id}/units and /units/{unit}/log-lines answer: the server's systemd units as the logs worker
// listed them, and one unit's last log lines.
export type UnitState =
  | "running"
  | "failed"
  | "active"
  | "inactive"
  | "activating"
  | "deactivating"
  | "reloading"
  | "unknown";
export type Unit = {
  unit: string;
  description: string;
  state: UnitState;
  sub: string;
  /** UnitFileState as systemd says it, such as "enabled" or "static"; "" when unknown. */
  enabled: string;
  memory_bytes: number | null;
  /** When the unit last changed state. */
  since: string | null;
  main_pid: number | null;
};
export type UnitsAnswer = {
  status: ListingStatus;
  read_at: string | null;
  truncated: boolean;
  /** The group's "Require a reason": Stop and Disable then need one. */
  require_reason: boolean;
  units: Unit[];
};
export type LogLine = { time: string; priority: string | null; text: string };
export type UnitLinesAnswer = { status: ListingStatus; read_at: string | null; lines: LogLine[] };

/** Lists a server's units; an automatic re-read, so it never keeps an idle session alive. */
export function readUnits(serverId: string): Promise<UnitsAnswer> {
  return apiFetch(`/servers/${serverId}/units`, { background: true });
}

/** Reads a unit's last log lines, which a person asked for. */
export function readUnitLines(serverId: string, unit: string): Promise<UnitLinesAnswer> {
  return apiFetch(`/servers/${serverId}/units/${encodeURIComponent(unit)}/log-lines`);
}
