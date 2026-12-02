"use client";

import { CopyIcon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { formatTime } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useRefresh } from "@/hooks/use-refresh";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { driveErrorText } from "@/lib/desktop/drive";
import { listFileActions } from "@/lib/remote-sessions";
import { fileErrorText, formatBytes, type FileAction, type FileHash } from "@/lib/terminal/files";

const ACTION_LABELS: Record<string, string> = {
  "sftp.uploaded": "Uploaded",
  "sftp.downloaded": "Downloaded",
  "sftp.edited": "Edited",
  "sftp.renamed": "Renamed",
  "sftp.deleted": "Deleted",
  "drive.uploaded": "Uploaded to shared drive",
  "drive.downloaded": "Downloaded from shared drive",
};

/** A clipboard use, by its direction; its content is never recorded, only its size. */
const CLIPBOARD_LABELS: Record<string, string> = {
  to_server: "Clipboard to server",
  to_browser: "Clipboard to browser",
};

/** How many characters of a hash the table shows; the full one is in its title and its copy button. */
const SHORT_HASH = 12;

function actionLabel(row: FileAction): string {
  if (row.action === "remote_session.clipboard") {
    return row.direction !== null && Object.hasOwn(CLIPBOARD_LABELS, row.direction)
      ? CLIPBOARD_LABELS[row.direction]
      : "Clipboard";
  }
  const label = Object.hasOwn(ACTION_LABELS, row.action) ? ACTION_LABELS[row.action] : row.action;
  return row.via === "editor" ? `${label} (editor)` : label;
}

function pathOf(row: FileAction): string {
  if (row.new_path !== null) return `${row.path ?? ""} → ${row.new_path}`;
  return row.path ?? "";
}

/** "1.0 KiB, 0123456789ab": the size and the start of the hash of a replaced file, or of a file before an edit. */
function hashText({ size, sha256 }: FileHash): string {
  const parts = [size === null ? null : formatBytes(size), sha256 === null ? null : sha256.slice(0, SHORT_HASH)];
  return parts.filter((part) => part !== null).join(", ");
}

/** The reason of a failure, in the words of the panel that refused it. */
function failureText(row: FileAction, reason: string): string {
  return row.action.startsWith("drive.") ? driveErrorText(reason) : fileErrorText(reason);
}

/**
 * The file actions of a session, on its Audit page (mockup screen 6): a terminal's uploads, downloads, edits, renames
 * and deletes, or a desktop's shared drive transfers and clipboard uses, with their path, size and SHA-256. A live
 * session's list is read again in the background.
 */
export function FileActions({
  sessionId,
  live = false,
  desktop = false,
}: {
  sessionId: string;
  live?: boolean;
  desktop?: boolean;
}) {
  const [list, setList] = useState<{ items: FileAction[]; truncated: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listFileActions(sessionId, false).then(
      (answer) => {
        setList(answer);
        setError(null);
      },
      (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
    );
  }, [sessionId]);

  // A background re-read fails silently: the list shown stays.
  const refresh = useCallback(() => {
    listFileActions(sessionId, true).then(setList, () => {});
  }, [sessionId]);
  useRefresh(refresh, live);

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h3>{desktop ? "File and clipboard actions" : "File actions"}</h3>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
        {list === null && error === null && <Skeleton className="h-24 w-full" />}
        {list !== null && list.items.length === 0 && (
          <p className="text-muted-foreground">
            {desktop ? "No file or clipboard actions in this session." : "No file actions in this session."}
          </p>
        )}
        {list !== null && list.items.length > 0 && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Time</TableHead>
                <TableHead>Action</TableHead>
                <TableHead>Path</TableHead>
                <TableHead>Size</TableHead>
                <TableHead>SHA-256</TableHead>
                <TableHead>Result</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {list.items.map((row) => (
                <ActionRow key={row.seq} row={row} />
              ))}
            </TableBody>
          </Table>
        )}
        {list?.truncated && <p className="text-muted-foreground">Showing the first 500 file actions.</p>}
      </CardContent>
    </Card>
  );
}

function ActionRow({ row }: { row: FileAction }) {
  const failed = row.result === "failure";
  return (
    <TableRow>
      <TableCell className="whitespace-nowrap">{formatTime(row.time)}</TableCell>
      <TableCell className="whitespace-nowrap">{actionLabel(row)}</TableCell>
      <TableCell className="font-mono break-all whitespace-normal">{pathOf(row)}</TableCell>
      <TableCell className="whitespace-nowrap">{row.size === null ? "" : formatBytes(row.size)}</TableCell>
      <TableCell className="font-mono">
        {row.sha256 !== null && (
          <div className="flex items-center gap-1">
            <span title={row.sha256}>{row.sha256.slice(0, SHORT_HASH)}</span>
            <CopyHash sha256={row.sha256} path={row.path ?? ""} />
          </div>
        )}
        {row.replaced !== null && <p className="text-muted-foreground">{`Replaced: ${hashText(row.replaced)}`}</p>}
        {row.before !== null && <p className="text-muted-foreground">{`Before: ${hashText(row.before)}`}</p>}
      </TableCell>
      <TableCell className="whitespace-normal">
        {failed ? (
          <div className="space-y-1">
            <Badge variant="destructive">Failed</Badge>
            {row.reason !== null && <p>{failureText(row, row.reason)}</p>}
            {row.bytes_sent !== null && <p className="text-muted-foreground">{`${formatBytes(row.bytes_sent)} sent`}</p>}
          </div>
        ) : (
          "Success"
        )}
      </TableCell>
    </TableRow>
  );
}

function CopyHash({ sha256, path }: { sha256: string; path: string }) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label={`Copy the SHA-256 of ${path}`}
      onClick={() => void navigator.clipboard.writeText(sha256)}
    >
      <CopyIcon />
    </Button>
  );
}
