import { ApiError, apiFetch } from "@/lib/api";
import type { FileAction } from "@/lib/terminal/files";

/** The recorded terminals and desktops of `/api/remote-sessions`, for Audit → Sessions and the session page. */

export type SessionProtocol = "ssh" | "rdp" | "vnc";
export const PROTOCOL_LABELS: Record<SessionProtocol, string> = { ssh: "SSH", rdp: "RDP", vnc: "VNC" };
export type RecordingState = "live" | "available" | "deleted" | "not_recorded";
export type RemoteSession = {
  id: string;
  protocol: SessionProtocol;
  user_id: string;
  user_name: string;
  server_id: string | null;
  server_name: string;
  server_group_id: string;
  group_name: string | null;
  account: string;
  reason: string | null;
  source_ip: string | null;
  started_at: string;
  ended_at: string | null;
  end_reason: string | null;
  exit_status: number | null;
  ended_by_name: string | null;
  end_note: string | null;
  recording_state: RecordingState;
  recording_bytes: number | null;
  recording_until: string | null;
};
export type SessionList = {
  items: RemoteSession[];
  has_more: boolean;
  people: { id: string; name: string }[];
  servers: string[];
};
export type SessionFilters = {
  state?: "live" | "ended";
  person?: string;
  server?: string;
  since?: string;
  type?: "terminal" | "desktop";
};

/** One page of sessions, newest first; empty filters and the first page stay out of the query. */
export function listSessions(filters: SessionFilters, page = 1, background = false): Promise<SessionList> {
  const params = new URLSearchParams();
  for (const key of ["state", "person", "server", "since", "type"] as const) {
    const value = filters[key];
    if (value) params.set(key, value);
  }
  if (page > 1) params.set("page", String(page));
  const query = params.toString();
  return apiFetch<SessionList>(query === "" ? "/remote-sessions" : `/remote-sessions?${query}`, { background });
}

export function getSession(id: string): Promise<RemoteSession> {
  return apiFetch<RemoteSession>(`/remote-sessions/${id}`);
}

/** The session's file actions, oldest first, at most 500; `truncated` says more were recorded. */
export function listFileActions(id: string, background = false): Promise<{ items: FileAction[]; truncated: boolean }> {
  return apiFetch<{ items: FileAction[]; truncated: boolean }>(`/remote-sessions/${id}/file-actions`, { background });
}

/** Asks the backend to end a live session; `closed` tells whether it closed within the backend's wait. */
export function terminateSession(id: string, reason: string | null): Promise<{ closed: boolean }> {
  return apiFetch<{ closed: boolean }>(`/remote-sessions/${id}/terminate`, { body: { reason } });
}

/**
 * The decrypted recording of an ended session, read as it streams; `onProgress` gets the bytes loaded so far.
 * A refusal throws `ApiError` with its detail (`recording_deleted`, `not_recorded`, `still_live`, …).
 */
export async function fetchRecording(id: string, onProgress?: (loaded: number) => void): Promise<Uint8Array> {
  let response: Response;
  try {
    response = await fetch(`/api/remote-sessions/${id}/recording`, { credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "unreachable");
  }
  if (!response.ok) {
    const json: unknown = await response.json().catch(() => null);
    const raw = (json as { detail?: unknown } | null)?.detail;
    throw new ApiError(response.status, typeof raw === "string" ? raw : "invalid");
  }
  const chunks: Uint8Array[] = [];
  let loaded = 0;
  if (response.body !== null) {
    const reader = response.body.getReader();
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        loaded += value.length;
        onProgress?.(loaded);
      }
    } catch {
      throw new ApiError(0, "unreachable");
    }
  }
  const bytes = new Uint8Array(loaded);
  let at = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, at);
    at += chunk.length;
  }
  return bytes;
}

const END_REASON_LABELS: Record<string, string> = {
  exited: "Exited",
  idle: "Idle timeout",
  terminated: "Ended by an Owner",
  recording_failed: "Recording failed",
  recording_limit: "Recording limit",
  backend_restarted: "Backend restarted",
  disconnected: "Browser left",
  signed_out: "Signed out",
  forbidden: "Access removed",
  not_found: "Access removed",
  account_not_allowed: "Access removed",
  connection_lost: "Connection lost",
  error: "Error",
};

/** The short table text for why a session ended; nothing while it is live. */
export function endReasonLabel(reason: string | null): string {
  if (reason === null) return "";
  return Object.hasOwn(END_REASON_LABELS, reason) ? END_REASON_LABELS[reason] : "Ended";
}

export const RECORDING_STATE_TEXTS: Record<RecordingState, string> = {
  live: "Live",
  available: "Available",
  deleted: "Deleted after retention",
  not_recorded: "Not recorded",
};

/** The address every `remote_session.*` audit event links to. */
export function auditSessionHref(id: string): string {
  return `/audit/sessions/${id}`;
}
