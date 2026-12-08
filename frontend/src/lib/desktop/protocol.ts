/**
 * The desktop socket's messages (see `backend/app/desktop/socket.py`), the Guacamole instructions it carries as binary
 * frames, and the texts of its refusals, failures and ends. A detail or reason is kept as a string: a newer backend
 * may send one this page does not know yet.
 */

export const DESKTOP_PATH = "/api/ws/desktop";
export const DESKTOP_WATCH_PATH = "/api/ws/desktop/watch";
/** The instruction that ends a whole recording; a replay without it is damaged. */
export const RECORDING_MARKER = "9.megoo-end;";

export type DesktopProtocol = "rdp" | "vnc";

export type DesktopRefusedDetail =
  | "not_found"
  | "forbidden"
  | "desktop_off"
  | "host_key_not_pinned"
  | "host_key_changed"
  | "account_not_allowed"
  | "too_many_sessions"
  | "outside_allowed_hours"
  | "reason_required"
  | "second_factor_required"
  | "invalid_message";
export type DesktopFailedDetail =
  | "unreachable"
  | "sign_in_refused"
  | "host_key_changed"
  | "guacd_unavailable"
  | "desktop_error"
  | "undecryptable"
  | "vault_unavailable"
  /** Not the backend's: the page could not load guacamole-common-js or make the client. */
  | "client_failed"
  /** Not the backend's: the socket closed with 4401 before the desktop opened. */
  | "signed_out";
export type DesktopEndReason =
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
  | "recording_limit"
  | "server_closed"
  | "session_conflict"
  | "desktop_off"
  | "host_key_changed";

export type DesktopOpenMessage = {
  type: "open";
  server_id: string;
  account_id: string;
  reason: string | null;
  width: number;
  height: number;
  dpi: number;
};

export type DesktopServerMessage =
  | { type: "refused"; detail: string }
  | { type: "accepted" }
  | { type: "failed"; detail: string }
  | {
      type: "opened";
      session_id: string;
      protocol: DesktopProtocol;
      idle_seconds: number;
      clipboard: boolean;
      drive: boolean;
    }
  | { type: "watchers"; count: number }
  | { type: "active" }
  | { type: "ended"; reason: string; duration_seconds: number; note: string | null }
  | { type: "instructions"; bytes: Uint8Array };

/** The address of a desktop socket, the desktop's own by default, on the page's own host. */
export function desktopSocketUrl(location: Pick<Location, "protocol" | "host">, path: string = DESKTOP_PATH): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}${path}`;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A frame of the socket as a message: a binary frame is instructions, a text frame JSON. Anything else is null. */
export function parseDesktopMessage(data: unknown): DesktopServerMessage | null {
  if (data instanceof ArrayBuffer) return { type: "instructions", bytes: new Uint8Array(data) };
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
      return typeof m.session_id === "string" &&
        (m.protocol === "rdp" || m.protocol === "vnc") &&
        typeof m.idle_seconds === "number"
        ? {
            type: "opened",
            session_id: m.session_id,
            protocol: m.protocol,
            idle_seconds: m.idle_seconds,
            clipboard: m.clipboard === true,
            drive: m.drive === true,
          }
        : null;
    case "watchers":
      return typeof m.count === "number" ? { type: "watchers", count: m.count } : null;
    case "ended":
      return typeof m.reason === "string"
        ? {
            type: "ended",
            reason: m.reason,
            duration_seconds: typeof m.duration_seconds === "number" ? m.duration_seconds : 0,
            note: typeof m.note === "string" ? m.note : null,
          }
        : null;
    default:
      return null;
  }
}

/** One Guacamole instruction: each element prefixed by its length in code points, as the backend's `guac.encode`. */
export function encodeInstruction(opcode: string, ...args: string[]): string {
  return [opcode, ...args].map((element) => `${[...element].length}.${element}`).join(",") + ";";
}

export const DESKTOP_REFUSED_TEXTS: Record<DesktopRefusedDetail, string> = {
  not_found: "This server does not exist any more, or you can no longer see its group.",
  forbidden: "You do not have Connect desktop on this server's group.",
  desktop_off: "This server has no desktop: add a desktop account, or a VNC port for a Linux server.",
  host_key_not_pinned: "The server's certificate is not pinned yet. Pin it before opening a desktop.",
  host_key_changed: "The server's certificate has changed. An Admin must review it before anyone connects.",
  account_not_allowed: "This account is not one of the server's desktop accounts.",
  too_many_sessions: "You have 10 terminals and desktops open. Close one first.",
  outside_allowed_hours: "Desktops on this group are allowed only during its hours.",
  reason_required: "This group requires a reason for every desktop.",
  second_factor_required: "This group requires an authenticator code. Enter it again.",
  invalid_message: "The desktop could not be opened: the request was not valid.",
};

export const DESKTOP_FAILED_TEXTS: Record<DesktopFailedDetail, string> = {
  unreachable: "The server did not answer. Check that it accepts desktop connections from MegooITAdmin.",
  sign_in_refused: "The server refused the account's password.",
  host_key_changed: "The server presented another certificate. The connection stopped before signing in.",
  guacd_unavailable: "The desktop service (guacd) is not running.",
  desktop_error: "The desktop connection failed.",
  undecryptable: "The account's password cannot be read any more. An Admin must set it again.",
  vault_unavailable:
    "The account's password cannot be read right now: the vault is not answering. Try again in a moment.",
  client_failed: "This page could not show the desktop. Reload the page and connect again.",
  signed_out: "You were signed out.",
};

export const DESKTOP_ENDED_TEXTS: Record<DesktopEndReason, string> = {
  disconnected: "The connection to MegooITAdmin was lost.",
  idle: "The session ended because the keyboard and mouse were not used for the group's idle timeout.",
  signed_out: "You were signed out.",
  forbidden: "You no longer have Connect desktop on this server's group.",
  not_found: "This server was removed, or you can no longer see its group.",
  account_not_allowed: "This account was removed from the server's desktop accounts.",
  connection_lost: "The connection to the server was lost.",
  error: "The session ended because of an unexpected error.",
  backend_restarted: "The session ended because MegooITAdmin restarted.",
  terminated: "An Owner ended this session.",
  recording_failed: "The session ended because its recording could not be written.",
  recording_limit: "The session ended because its recording reached the size limit.",
  server_closed: "The desktop was closed on the server, or you signed out of Windows.",
  session_conflict: "Another sign-in took over this Windows session.",
  desktop_off: "The server's desktop was turned off.",
  host_key_changed: "The server's certificate has changed. An Admin must review it before anyone connects.",
};

/** The text for a `refused` detail. */
export function desktopRefusedText(detail: string): string {
  return Object.hasOwn(DESKTOP_REFUSED_TEXTS, detail)
    ? DESKTOP_REFUSED_TEXTS[detail as DesktopRefusedDetail]
    : "The desktop could not be opened.";
}

/** The text for a `failed` detail. */
export function desktopFailedText(detail: string): string {
  return Object.hasOwn(DESKTOP_FAILED_TEXTS, detail)
    ? DESKTOP_FAILED_TEXTS[detail as DesktopFailedDetail]
    : "The connection to the server failed.";
}

/** The text for the reason a desktop ended. */
export function desktopEndedText(reason: string): string {
  return Object.hasOwn(DESKTOP_ENDED_TEXTS, reason)
    ? DESKTOP_ENDED_TEXTS[reason as DesktopEndReason]
    : "The session ended.";
}
