import { apiFetch } from "@/lib/api";
import { fileErrorText, putFile, type Upload, type UploadOptions } from "@/lib/terminal/files";

/**
 * The Shared drive routes of a live RDP desktop (see `backend/app/desktop/drive_router.py`): its session's folder,
 * which the desktop shows as the drive MegooITAdmin.
 */

/** The name of the drive inside the desktop. */
export const DRIVE_NAME = "MegooITAdmin";

export type DriveKind = "file" | "folder" | "link" | "other";

/** One entry of a folder; a link is listed, never followed, and `size` is a file's only. */
export type DriveEntry = { name: string; kind: DriveKind; size: number | null; modified: string | null };

/** A folder; `parent` is null at the root, and `max_bytes` is the largest upload or download. */
export type DriveFolder = { path: string; parent: string | null; entries: DriveEntry[]; max_bytes: number };

function base(sessionId: string): string {
  return `/remote-sessions/${sessionId}/drive`;
}

function query(path: string): string {
  return `?path=${encodeURIComponent(path)}`;
}

/** A folder of the drive by path; "/" is its root. */
export function listDrive(sessionId: string, path: string): Promise<DriveFolder> {
  return apiFetch<DriveFolder>(base(sessionId) + query(path));
}

/** Upload `file` to `path` on the drive, as `uploadFile` does on a terminal's server. */
export function uploadToDrive(
  sessionId: string,
  path: string,
  file: Blob,
  options: UploadOptions,
  makeXhr: () => XMLHttpRequest = () => new XMLHttpRequest(),
): Upload {
  return putFile(`/api${base(sessionId)}/content${query(path)}&replace=${options.replace}`, file, options, makeXhr);
}

/** The address a link downloads a file of the drive from. */
export function driveDownloadHref(sessionId: string, path: string): string {
  return `/api${base(sessionId)}/content${query(path)}`;
}

const DRIVE_ERRORS: Record<string, string> = {
  drive_off: "The group's policy does not allow the shared drive.",
  not_live: "The desktop ended, and its shared drive with it.",
};

/** The text for a refusal of a drive route; the rest are the terminal's file texts. */
export function driveErrorText(detail: string): string {
  return Object.hasOwn(DRIVE_ERRORS, detail) ? DRIVE_ERRORS[detail] : fileErrorText(detail);
}
