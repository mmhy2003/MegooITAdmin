import { apiFetch } from "@/lib/api";

/** One protected name of a server group: no action may touch a process of that name on the group's servers. */
export type ProtectedName = { id: string; name: string; created_at: string };

/** A group's protected names, and whether this person may add and remove them. */
export type ProtectedNames = { can_manage: boolean; names: ProtectedName[] };

// The rules of NameIn in backend/app/processes/schemas.py. Linux keeps 15 characters of a process name.
const NAME = /^[^\s\p{Cc}/]{1,15}$/u;

/** Whether the value can be a process name: 1 to 15 characters, no whitespace, no control characters, no "/". */
export function checkName(value: string): boolean {
  return NAME.test(value);
}

function pathOf(groupId: string): string {
  return `/server-groups/${groupId}/protected-processes`;
}

/** The protected names of a group. */
export function listNames(groupId: string): Promise<ProtectedNames> {
  return apiFetch<ProtectedNames>(pathOf(groupId));
}

/** Adds a protected name; a refusal throws `ApiError` (409 `too_many_names` or `name_exists`). */
export function addName(groupId: string, name: string): Promise<ProtectedName> {
  return apiFetch<ProtectedName>(pathOf(groupId), { method: "POST", body: { name } });
}

/** Removes a protected name. */
export function removeName(groupId: string, id: string): Promise<void> {
  return apiFetch<void>(`${pathOf(groupId)}/${id}`, { method: "DELETE" });
}
