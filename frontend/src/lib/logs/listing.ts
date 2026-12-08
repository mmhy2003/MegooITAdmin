import { apiFetch } from "@/lib/api";

// What /api/servers/{id}/log-units and /log-files answer: the server's services and the files its group's patterns
// allow, as the logs worker listed them on the server.
export type UnitState =
  | "running"
  | "failed"
  | "active"
  | "inactive"
  | "activating"
  | "deactivating"
  | "reloading"
  | "unknown";
export type ListedUnit = { unit: string; description: string; state: UnitState };
export type ListingStatus =
  | "ok"
  | "host_key_not_pinned"
  | "host_key_changed"
  | "unreachable"
  | "key_refused"
  | "ssh_error"
  | "timeout"
  | "not_available"
  | "failed"
  | "worker_unavailable"
  | "vault_unavailable";
export type UnitsListing = { status: ListingStatus; units: ListedUnit[]; truncated: boolean };
export type FilesListing = { status: ListingStatus; files: string[]; truncated: boolean };

/** The most entries one listing holds; past them it is `truncated`. */
export const MAX_UNITS = 1000;
export const MAX_FILES = 500;

export function readUnits(serverId: string): Promise<UnitsListing> {
  return apiFetch(`/servers/${serverId}/log-units`);
}

export function readFiles(serverId: string): Promise<FilesListing> {
  return apiFetch(`/servers/${serverId}/log-files`);
}

/**
 * The items whose texts hold the query, without regard to case: those whose name (the first text) starts with it
 * first, then by name. An empty query keeps every item, by name.
 */
export function narrow<T>(items: T[], query: string, texts: (item: T) => string[]): T[] {
  const q = query.toLowerCase();
  return items
    .map((item) => ({ item, all: texts(item) }))
    .filter(({ all }) => all.some((text) => text.toLowerCase().includes(q)))
    .map(({ item, all }) => ({ item, name: all[0] ?? "", later: !(all[0] ?? "").toLowerCase().startsWith(q) }))
    .sort((a, b) => Number(a.later) - Number(b.later) || a.name.localeCompare(b.name))
    .map(({ item }) => item);
}
