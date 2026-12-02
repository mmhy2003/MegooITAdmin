import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { formatBytes as formatMetricBytes } from "@/lib/metrics";

/** The file routes of a live terminal (see `backend/app/remote/files_router.py`) and the rules the panel shares. */

export type FileKind = "file" | "folder" | "link" | "other";

/**
 * One entry of a folder. `target_kind` is what a link leads to (null for anything else, or a link that leads
 * nowhere); `broken_name` marks a name that is not UTF-8: it is listed, without actions.
 */
export type FileEntry = {
  name: string;
  kind: FileKind;
  size: number | null;
  modified: string | null;
  mode: number | null;
  link_target: string | null;
  target_kind: FileKind | null;
  broken_name: boolean;
};

/** A folder; `parent` is null at the root, and `max_bytes` is the largest upload or download. */
export type Folder = {
  path: string;
  parent: string | null;
  entries: FileEntry[];
  truncated: boolean;
  max_bytes: number;
};

export type DownloadCheck = { path: string; name: string; size: number };
export type TextFile = { path: string; content: string; size: number; sha256: string; modified: string | null };
export type TextSave = { path: string; content: string; expected_sha256: string; overwrite: boolean };
export type TextSaved = { path: string; size: number; sha256: string; modified: string | null };
export type Uploaded = { path: string; size: number; sha256: string };
export type Renamed = { path: string; new_path: string };
export type Deleted = { path: string };

export type FileHash = { size: number | null; sha256: string | null };

/** A file event of a session, as its Audit page lists it. Only what the event recorded is set. */
export type FileAction = {
  seq: number;
  time: string;
  action: string;
  result: string;
  actor_name: string;
  path: string | null;
  new_path: string | null;
  kind: string | null;
  size: number | null;
  sha256: string | null;
  reason: string | null;
  via: string | null;
  direction: string | null;
  bytes_sent: number | null;
  overwrite: boolean;
  replaced: FileHash | null;
  before: FileHash | null;
  link_target: string | null;
};

/** The largest file the editor opens, in bytes, as the backend's limit. */
export const TEXT_MAX = 1_048_576;

function base(sessionId: string): string {
  return `/remote-sessions/${sessionId}/files`;
}

function query(path: string): string {
  return `?path=${encodeURIComponent(path)}`;
}

/** A folder by path, or the account's home folder without one. */
export function listFolder(sessionId: string, path?: string): Promise<Folder> {
  return apiFetch<Folder>(base(sessionId) + (path === undefined ? "" : query(path)));
}

/** Whether a file can be downloaded; the backend records a refusal. */
export function checkDownload(sessionId: string, path: string): Promise<DownloadCheck> {
  return apiFetch<DownloadCheck>(`${base(sessionId)}/check${query(path)}`);
}

/** The address the browser downloads a file from. */
export function downloadUrl(sessionId: string, path: string): string {
  return `/api${base(sessionId)}/content${query(path)}`;
}

/**
 * Let the browser fetch `url` through a link with `download`. It never unloads the page, so a refusal that arrives
 * after the check (a JSON error, not an attachment) cannot replace the app and end its terminals.
 */
function clickDownload(url: string): void {
  const link = document.createElement("a");
  link.href = url;
  link.download = "";
  link.hidden = true;
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
  }
}

/**
 * Download a file: check it first, so a refusal is shown on the page, then let the browser fetch it. The browser
 * saves it, as the answer is an attachment.
 */
export async function startDownload(
  sessionId: string,
  path: string,
  start: (url: string) => void = clickDownload,
): Promise<void> {
  await checkDownload(sessionId, path);
  start(downloadUrl(sessionId, path));
}

export function readText(sessionId: string, path: string): Promise<TextFile> {
  return apiFetch<TextFile>(`${base(sessionId)}/text${query(path)}`);
}

/** Save the editor's text. `expected_sha256` is the hash when it opened; `overwrite` saves over a change. */
export function saveText(sessionId: string, save: TextSave): Promise<TextSaved> {
  return apiFetch<TextSaved>(`${base(sessionId)}/text`, { method: "PUT", body: save });
}

/** Rename or move; it never replaces a file. */
export function renameFile(sessionId: string, path: string, newPath: string): Promise<Renamed> {
  return apiFetch<Renamed>(`${base(sessionId)}/rename`, { body: { path, new_path: newPath } });
}

/** Delete a file, a link or an empty folder. */
export function deleteFile(sessionId: string, path: string): Promise<Deleted> {
  return apiFetch<Deleted>(`${base(sessionId)}/delete`, { body: { path } });
}

export type UploadOptions = { replace: boolean; onProgress?: (loaded: number, total: number) => void };
export type Upload = { promise: Promise<Uploaded>; cancel(): void };

/**
 * Upload `file` to `path` as the raw body of a PUT. An XHR rather than `fetch`, for the progress of the body.
 * A refusal rejects with `ApiError(status, detail)`, no answer with `unreachable`, and `cancel()` with `cancelled`.
 */
export function uploadFile(
  sessionId: string,
  path: string,
  file: Blob,
  options: UploadOptions,
  makeXhr: () => XMLHttpRequest = () => new XMLHttpRequest(),
): Upload {
  return putFile(`/api${base(sessionId)}/content${query(path)}&replace=${options.replace}`, file, options, makeXhr);
}

/** `file` as the raw body of a PUT to `url`, as `uploadFile` describes. */
export function putFile(url: string, file: Blob, options: UploadOptions, makeXhr: () => XMLHttpRequest): Upload {
  const xhr = makeXhr();
  const promise = new Promise<Uploaded>((resolve, reject) => {
    xhr.open("PUT", url);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => options.onProgress?.(e.loaded, e.lengthComputable ? e.total : file.size);
    xhr.onload = () => {
      let json: unknown = null;
      try {
        json = JSON.parse(xhr.responseText);
      } catch {
        // A proxy's page, not the backend's answer.
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(json as Uploaded);
        return;
      }
      const raw = (json as { detail?: unknown } | null)?.detail;
      reject(new ApiError(xhr.status, typeof raw === "string" ? raw : "invalid"));
    };
    xhr.onerror = () => reject(new ApiError(0, "unreachable"));
    xhr.onabort = () => reject(new ApiError(0, "cancelled"));
    xhr.send(file);
  });
  return { promise, cancel: () => xhr.abort() };
}

/** `name` in `folder`. */
export function joinPath(folder: string, name: string): string {
  return `${folder.replace(/\/+$/, "")}/${name}`;
}

/** The folder that holds `path`; null for the root. */
export function parentOf(path: string): string | null {
  const trimmed = path.replace(/\/+$/, "");
  if (trimmed === "") return null;
  const cut = trimmed.lastIndexOf("/");
  return cut <= 0 ? "/" : trimmed.slice(0, cut);
}

/** `path` renamed to `newName` in the same folder; null when the new name is not a plain name. */
export function renamedPath(path: string, newName: string): string | null {
  if (newName === "" || newName === "." || newName === ".." || newName.includes("/")) return null;
  const folder = parentOf(path);
  return folder === null ? null : joinPath(folder, newName);
}

/** What opening an entry does: enter it, edit it, download it, or nothing. */
export function opensAs(entry: FileEntry): "folder" | "editor" | "download" | null {
  if (entry.broken_name) return null;
  const kind = entry.kind === "link" ? entry.target_kind : entry.kind;
  if (kind === "folder") return "folder";
  if (kind !== "file") return null;
  return entry.size !== null && entry.size <= TEXT_MAX ? "editor" : "download";
}

/** A size in binary units: "1.5 KiB". */
export function formatBytes(n: number): string {
  return formatMetricBytes(n);
}

const FILE_ERRORS: Record<string, string> = {
  no_such_file: "It does not exist any more.",
  permission_denied: "This account may not do this here.",
  exists: "A file with this name exists already.",
  not_empty: "Only an empty folder can be deleted.",
  not_a_file: "This is not a file.",
  is_a_directory: "This is a folder.",
  not_a_folder: "This is not a folder.",
  too_large: "It is larger than the limit of this installation.",
  not_text: "This file is not text, so the editor cannot open it. Download it instead.",
  changed_on_server: "The file changed on the server since you opened it.",
  too_many_transfers: "Three transfers are running. Wait for one to finish.",
  hash_failed: "Its hash could not be computed, so nothing was done. Use the terminal for files this large.",
  sftp_unavailable: "This server does not offer SFTP.",
  connection_lost: "The connection to the server was lost.",
  sftp_failure: "The server refused it.",
  file_transfer_off: messageFor("file_transfer_off"),
  not_live: messageFor("not_live"),
  cross_site: "The download was refused because it did not come from this page.",
  bad_path: "This path is not allowed.",
  cancelled: "Cancelled.",
};

/** The text for a refusal of a file route. */
export function fileErrorText(detail: string): string {
  return Object.hasOwn(FILE_ERRORS, detail) ? FILE_ERRORS[detail] : messageFor(detail);
}
