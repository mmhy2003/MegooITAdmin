import type { GrantOut, PlatformRole, ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";

/** The write-only secrets of `/api/secrets`: no call here ever reads a value back. */

export const SECRET_TYPES = ["ssh_key", "password", "api_token", "database_credential"] as const;
export type SecretType = (typeof SECRET_TYPES)[number];
export const TYPE_LABELS: Record<SecretType, string> = {
  ssh_key: "SSH key",
  password: "Password",
  api_token: "API token",
  database_credential: "Database credential",
};

export type Secret = {
  id: string;
  name: string;
  group_id: string | null;
  group_name: string | null;
  type: SecretType;
  description: string | null;
  env_var: string | null;
  rotate_by: string | null;
  value_set_at: string;
  created_at: string;
  updated_at: string;
  server_ids: string[];
  last_used_at: string | null;
};
export type SecretUse = {
  id: string;
  used_at: string;
  server_id: string | null;
  server_name: string | null;
  tool: string | null;
};
export type UsagePage = { items: SecretUse[]; has_more: boolean };
export type NewSecret = {
  name: string;
  group_id: string | null;
  type: SecretType;
  description: string | null;
  env_var: string | null;
  rotate_by: string | null;
  value: string;
  server_ids: string[];
};
/** Only the fields sent change; null clears one. */
export type SecretPatch = Partial<Pick<Secret, "description" | "env_var" | "rotate_by">>;

export function listSecrets(background = false): Promise<Secret[]> {
  return apiFetch<Secret[]>("/secrets", { background });
}

export function createSecret(body: NewSecret): Promise<Secret> {
  return apiFetch<Secret>("/secrets", { method: "POST", body });
}

export function updateSecret(id: string, patch: SecretPatch): Promise<Secret> {
  return apiFetch<Secret>(`/secrets/${id}`, { method: "PATCH", body: patch });
}

/** Replaces the value; `rotate_by` is the next rotation date, or null for none. */
export function rotateSecret(id: string, body: { value: string; rotate_by: string | null }): Promise<Secret> {
  return apiFetch<Secret>(`/secrets/${id}/value`, { method: "PUT", body });
}

/** Replaces the whole set of servers the secret is allowed on. */
export function setSecretServers(id: string, serverIds: string[]): Promise<Secret> {
  return apiFetch<Secret>(`/secrets/${id}/servers`, { method: "PUT", body: { server_ids: serverIds } });
}

/** One page of the usage log, newest first; the first page stays out of the query. */
export function secretUsage(id: string, page = 1): Promise<UsagePage> {
  return apiFetch<UsagePage>(page > 1 ? `/secrets/${id}/usage?page=${page}` : `/secrets/${id}/usage`);
}

export function deleteSecret(id: string): Promise<void> {
  return apiFetch<void>(`/secrets/${id}`, { method: "DELETE" });
}

export type RotationState = { kind: "none" } | { kind: "due" } | { kind: "soon"; days: number };

/** "due" on or after the rotation date, "soon" in the 14 days before it. Both are ISO days (YYYY-MM-DD). */
export function rotationState(rotateBy: string | null, today: string): RotationState {
  if (rotateBy === null) return { kind: "none" };
  const days = Math.round((Date.parse(`${rotateBy}T00:00:00Z`) - Date.parse(`${today}T00:00:00Z`)) / 86_400_000);
  if (days <= 0) return { kind: "due" };
  if (days <= 14) return { kind: "soon", days };
  return { kind: "none" };
}

/** The person's local day as YYYY-MM-DD. */
export function todayOf(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

const DAY_FORMAT = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeZone: "UTC" });

/** An ISO day (YYYY-MM-DD) as "5 Jan 2026", the same day in every time zone. */
export function formatDay(iso: string): string {
  return DAY_FORMAT.format(new Date(`${iso}T00:00:00Z`));
}

const MIN_VALUE_BYTES = 8;
const MAX_VALUE_BYTES = 65_536;

export const VALUE_RULE = "The value must be 8 bytes to 64 KiB, without a NUL character.";

/** Why the backend would refuse `value`, or null; it counts UTF-8 bytes, without surrounding ASCII whitespace. */
export function valueProblem(value: string): string | null {
  if (value === "") return "Enter the value.";
  if (value.includes("\0")) return "A value cannot hold a NUL character.";
  if (new TextEncoder().encode(value).length > MAX_VALUE_BYTES) return "A value is at most 64 KiB.";
  const trimmed = value.replace(/^[\t\n\v\f\r ]+|[\t\n\v\f\r ]+$/g, "");
  if (new TextEncoder().encode(trimmed).length < MIN_VALUE_BYTES) return "A value needs at least 8 characters.";
  return null;
}

/** Whether `e` is a 422 that refused the `value` field. */
export function valueRefused(e: unknown): boolean {
  if (!(e instanceof ApiError) || e.status !== 422) return false;
  const detail = e.body.detail;
  if (!Array.isArray(detail)) return false;
  return detail.some((item: unknown) => {
    const loc = (item as { loc?: unknown } | null)?.loc;
    return Array.isArray(loc) && loc.includes("value");
  });
}

/**
 * Whose secrets the person manages: an Owner the platform's and every group's, an Admin those of the groups where
 * they hold Manage secrets, an Auditor none.
 */
export function secretScopes(
  platformRole: PlatformRole | null,
  grants: GrantOut[],
  groups: ServerGroup[],
): { platform: boolean; groupIds: string[] } {
  if (platformRole === "owner") return { platform: true, groupIds: groups.map((g) => g.id) };
  if (platformRole === "auditor") return { platform: false, groupIds: [] };
  return { platform: false, groupIds: grants.filter((g) => g.manage_secrets).map((g) => g.group_id) };
}
