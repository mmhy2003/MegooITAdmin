import { apiFetch } from "@/lib/api";
import type { DesktopAccess } from "@/lib/terminal/policy";

/** A server's desktop accounts (`/api/servers/{id}/desktop-accounts`) and what its desktop needs. No password ever
 * comes back: one goes in when an account is added or its password changed. */

export const MAX_DESKTOP_ACCOUNTS = 8;

/** The label is "DOMAIN\user", "user", or "VNC password" for an account without a user name. */
export type DesktopAccount = {
  id: string;
  username: string | null;
  domain: string | null;
  label: string;
  created_at: string;
  updated_at: string;
};
export type DesktopAccountBody = { username: string | null; domain: string | null; password: string };
/** Only the fields given change; a user name or a domain is cleared with null, a password only replaced. */
export type DesktopAccountPatch = Partial<DesktopAccountBody>;

export function listDesktopAccounts(serverId: string): Promise<DesktopAccount[]> {
  return apiFetch<DesktopAccount[]>(`/servers/${serverId}/desktop-accounts`);
}

export function addDesktopAccount(serverId: string, body: DesktopAccountBody): Promise<DesktopAccount> {
  return apiFetch<DesktopAccount>(`/servers/${serverId}/desktop-accounts`, { body });
}

export function changeDesktopAccount(
  serverId: string,
  id: string,
  patch: DesktopAccountPatch,
): Promise<DesktopAccount> {
  return apiFetch<DesktopAccount>(`/servers/${serverId}/desktop-accounts/${id}`, { method: "PATCH", body: patch });
}

export function removeDesktopAccount(serverId: string, id: string): Promise<void> {
  return apiFetch<void>(`/servers/${serverId}/desktop-accounts/${id}`, { method: "DELETE" });
}

/** The protocol, the accounts and the group's policy, for the connect dialog; 409 desktop_off without a desktop. */
export function getDesktopAccess(serverId: string): Promise<DesktopAccess> {
  return apiFetch<DesktopAccess>(`/servers/${serverId}/desktop-access`);
}

const ACCOUNT_ERRORS: Record<string, string> = {
  account_exists: "This server has that account already.",
  too_many_accounts: `A server allows up to ${MAX_DESKTOP_ACCOUNTS} desktop accounts.`,
  username_required: "A Windows desktop needs a user name.",
  desktop_off: "This server offers no desktop.",
};

/** What to show for a refused account or desktop-access request, from the API's detail. */
export function accountErrorText(detail: string): string {
  return Object.hasOwn(ACCOUNT_ERRORS, detail) ? ACCOUNT_ERRORS[detail] : "The account could not be saved. Try again.";
}
