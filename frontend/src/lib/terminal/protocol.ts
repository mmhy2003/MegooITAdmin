/**
 * The terminal socket's messages (see `backend/app/remote/terminal.py`), and the texts of its refusals and ends.
 * `opened` says whether the group allows file transfer; `active` says a file action moved the backend's idle clock.
 */

export const TERMINAL_PATH = "/api/ws/terminal";
/** The largest binary frame the browser sends: a paste goes in frames of this size, under the backend's 64 KiB. */
export const PASTE_CHUNK = 16384;

export type RefusedDetail =
  | "not_found"
  | "forbidden"
  | "not_an_ssh_server"
  | "host_key_not_pinned"
  | "host_key_changed"
  | "account_not_allowed"
  | "too_many_sessions"
  | "outside_allowed_hours"
  | "reason_required"
  | "second_factor_required"
  | "invalid_message";
export type FailedDetail = "unreachable" | "key_refused" | "ssh_error" | "host_key_changed" | "vault_unavailable";
export type EndReason =
  | "exited"
  | "disconnected"
  | "idle"
  | "signed_out"
  | "forbidden"
  | "not_found"
  | "account_not_allowed"
  | "connection_lost"
  | "error"
  | "backend_restarted"
  | "terminated"
  | "recording_failed"
  | "recording_limit";

export type OpenMessage = {
  type: "open";
  server_id: string;
  account: string;
  reason: string | null;
  cols: number;
  rows: number;
};
export type ResizeMessage = { type: "resize"; cols: number; rows: number };

/** A detail or reason is kept as a string: a newer backend may send one this page does not know yet. */
export type ServerMessage =
  | { type: "refused"; detail: string }
  | { type: "accepted" }
  | { type: "failed"; detail: string }
  | { type: "opened"; session_id: string; idle_seconds: number; file_transfer: boolean }
  | { type: "active" }
  | { type: "data"; bytes: Uint8Array }
  | { type: "watchers"; count: number }
  | { type: "ended"; reason: string; exit_status: number | null; duration_seconds: number; note: string | null };

/** The address of the terminal socket on the page's own host. */
export function terminalSocketUrl(location: Pick<Location, "protocol" | "host">): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}${TERMINAL_PATH}`;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A frame of the socket as a message: a binary frame is output, a text frame JSON. Anything else is null. */
export function parseServerMessage(data: unknown): ServerMessage | null {
  if (data instanceof ArrayBuffer) return { type: "data", bytes: new Uint8Array(data) };
  if (typeof data !== "string") return null;
  let m: unknown;
  try {
    m = JSON.parse(data);
  } catch {
    return null;
  }
  if (!isObject(m)) return null;
  switch (m.type) {
    case "accepted":
      return { type: "accepted" };
    case "active":
      return { type: "active" };
    case "refused":
    case "failed":
      return typeof m.detail === "string" ? { type: m.type, detail: m.detail } : null;
    case "opened":
      return typeof m.session_id === "string" && typeof m.idle_seconds === "number"
        ? {
            type: "opened",
            session_id: m.session_id,
            idle_seconds: m.idle_seconds,
            file_transfer: m.file_transfer === true,
          }
        : null;
    case "watchers":
      return typeof m.count === "number" ? { type: "watchers", count: m.count } : null;
    case "ended":
      return typeof m.reason === "string"
        ? {
            type: "ended",
            reason: m.reason,
            exit_status: typeof m.exit_status === "number" ? m.exit_status : null,
            duration_seconds: typeof m.duration_seconds === "number" ? m.duration_seconds : 0,
            note: typeof m.note === "string" ? m.note : null,
          }
        : null;
    default:
      return null;
  }
}

/** `bytes` cut into frames of at most `size` bytes; nothing for an empty input. */
export function chunks(bytes: Uint8Array, size: number = PASTE_CHUNK): Uint8Array[] {
  const parts: Uint8Array[] = [];
  for (let start = 0; start < bytes.length; start += size) parts.push(bytes.subarray(start, start + size));
  return parts;
}

export const REFUSED_TEXTS: Record<RefusedDetail, string> = {
  not_found: "This server does not exist any more, or you can no longer see its group.",
  forbidden: "You do not have Connect SSH on this server's group.",
  not_an_ssh_server: "Terminals are only for Linux servers.",
  host_key_not_pinned: "The server's host key is not pinned yet. Pin it before opening a terminal.",
  host_key_changed: "The server's host key has changed. An Admin must review it before anyone connects.",
  account_not_allowed: "This account is not one of the server's terminal accounts.",
  too_many_sessions: "You have 10 terminals open. Close one first.",
  outside_allowed_hours: "Terminals on this group are allowed only during its hours.",
  reason_required: "This group requires a reason for every terminal.",
  second_factor_required: "This group requires an authenticator code. Enter it again.",
  invalid_message: "The terminal could not be opened: the request was not valid.",
};

export const FAILED_TEXTS: Record<FailedDetail, string> = {
  unreachable: "The server did not answer. Check that it accepts SSH connections from MegooITAdmin.",
  key_refused:
    "The server refused the platform's key for this account. Add the platform's key to the account's authorized_keys.",
  ssh_error: "The SSH connection failed.",
  host_key_changed: "The server presented another host key. The connection stopped before signing in.",
  vault_unavailable:
    "The platform's SSH key cannot be read right now: the vault is not answering. Try again in a moment.",
};

export const ENDED_TEXTS: Record<EndReason, string> = {
  exited: "The shell ended.",
  disconnected: "The connection to MegooITAdmin was lost.",
  idle: "The session ended because nothing was typed for the group's idle timeout.",
  signed_out: "You were signed out.",
  forbidden: "You no longer have Connect SSH on this server's group.",
  not_found: "This server was removed, or you can no longer see its group.",
  account_not_allowed: "This account was removed from the server's terminal accounts.",
  connection_lost: "The connection to the server was lost.",
  error: "The session ended because of an unexpected error.",
  backend_restarted: "The session ended because MegooITAdmin restarted.",
  terminated: "An Owner ended this session.",
  recording_failed: "The session ended because its recording could not be written.",
  recording_limit: "The session ended because its recording reached the size limit.",
};

/** The text for a `refused` detail. */
export function refusedText(detail: string): string {
  return Object.hasOwn(REFUSED_TEXTS, detail)
    ? REFUSED_TEXTS[detail as RefusedDetail]
    : "The terminal could not be opened.";
}

/** The text for a `failed` detail. */
export function failedText(detail: string): string {
  return Object.hasOwn(FAILED_TEXTS, detail)
    ? FAILED_TEXTS[detail as FailedDetail]
    : "The connection to the server failed.";
}

/** The text for the reason a session ended. */
export function endedText(reason: string): string {
  return Object.hasOwn(ENDED_TEXTS, reason) ? ENDED_TEXTS[reason as EndReason] : "The session ended.";
}
