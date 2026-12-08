import type { ApiError } from "@/lib/api";
import { CONNECTION_REASONS, messageFor } from "@/lib/auth/messages";
import { clock } from "@/lib/processes/actions";

// What the Services and Containers tabs share: the status of a listing, what an action answers, and the sentences
// for a refusal, an action that was sent and a listing that failed.

/** How a listing of a server's units or containers went; only "ok" carries rows. */
export type ListingStatus =
  | "ok"
  | "not_available"
  | "denied"
  | "timeout"
  | "failed"
  | "worker_unavailable"
  | "host_key_not_pinned"
  | "host_key_changed"
  | "unreachable"
  | "key_refused"
  | "ssh_error"
  | "vault_unavailable";

/** What the backend answers to a verb it sent: the unit, or the container's name, and when. */
export type ActionDone = { name: string; verb: string; at: string };

/** The protected process that made the backend refuse an action. */
export type ProtectedMember = { name: string; pid: number; protection: string };

/** The protected member a 409 names, or null when it names none or a malformed one. */
export function memberOf(error: ApiError): ProtectedMember | null {
  const member = error.body.member;
  if (member === null || typeof member !== "object" || Array.isArray(member)) return null;
  const { name, pid, protection } = member as Record<string, unknown>;
  if (typeof name !== "string" || typeof pid !== "number" || typeof protection !== "string") return null;
  return { name, pid, protection };
}

/** The sentence for an action on `name` that the backend refused. */
export function refusalText(detail: string, name: string, member: ProtectedMember | null): string {
  switch (detail) {
    case "protected":
      return member === null
        ? `${name} runs a protected process. Nothing was sent.`
        : `${name} runs ${member.name} (PID ${member.pid}), a protected process. Nothing was sent.`;
    case "members_unreadable":
      return (
        "The server hides other accounts' processes or has too many to read, so protected processes cannot be " +
        "checked. Nothing was sent."
      );
    case "reason_required":
      return "This group asks for a reason.";
    case "denied":
      return "The server refused megoo-ctl. Run the setup script on this server again.";
    case "unit_not_found":
      return "systemd does not know this unit any more.";
    case "timeout":
      return "The server did not answer within 60 seconds. The action may still finish; the list will show it.";
    case "failed":
      return "The server reported a failure. The unit's last log lines may say why.";
    default:
      return messageFor(detail);
  }
}

/** The line shown above the table once a verb was sent, such as "Restart was sent to cron.service at 14:02:41." */
export function doneText(button: string, name: string, at: string): string {
  return `${button} was sent to ${name} at ${clock(at)}.`;
}

/** The sentence for a listing that failed. */
export function listingText(status: Exclude<ListingStatus, "ok">, what: "units" | "containers"): string {
  switch (status) {
    case "not_available":
      return what === "units" ? "systemd is not available on this server." : "Docker is not installed on this server.";
    case "denied":
      return "The server refused megoo-ctl. Run the setup script on this server again.";
    case "worker_unavailable":
      return "The logs worker is not running, so the server cannot be read.";
    case "timeout":
      return "The server did not answer in time.";
    case "vault_unavailable":
      return CONNECTION_REASONS.vault_unavailable.advice;
    default:
      return messageFor(status);
  }
}
