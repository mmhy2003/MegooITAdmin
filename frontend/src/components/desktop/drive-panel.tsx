"use client";

import { FileIcon, FolderIcon, LinkIcon } from "lucide-react";
import { Fragment, type ReactNode, useEffect, useRef, useState } from "react";
import { formatTime } from "@/components/profile/profile-page";
import { ReplaceDialog } from "@/components/terminal/file-dialogs";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { TransferList } from "@/components/terminal/transfer-list";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApiError } from "@/lib/api";
import {
  DRIVE_NAME,
  driveDownloadHref,
  type DriveEntry,
  driveErrorText,
  type DriveFolder,
  listDrive,
} from "@/lib/desktop/drive";
import { DesktopSession, type DesktopSnapshot } from "@/lib/desktop/session";
import { formatBytes, joinPath } from "@/lib/terminal/files";

/** Refusals of a listing that leave the panel nothing to show or do. */
const BLOCKING = new Set(["drive_off", "not_live"]);

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

/** A listing asked for; `n` tells two asks of the same path apart. */
type Request = { path: string; n: number };
type Listed = { n: number; error: string | null };
/** A file whose name exists in the folder it was uploaded to, waiting for the person to replace it or not. */
type Asking = { file: File; folder: string };

/** The breadcrumbs of `path`: the drive's root, then each folder on the way, with its path. */
function crumbs(path: string): { name: string; path: string }[] {
  const names = path.split("/").filter((name) => name !== "");
  return [
    { name: DRIVE_NAME, path: "/" },
    ...names.map((name, i) => ({ name, path: `/${names.slice(0, i + 1).join("/")}` })),
  ];
}

/**
 * The Shared drive panel of a live RDP desktop whose group allows the drive (mockup screen 4): browse the session's
 * folder, upload into it and download from it. Each action counts as activity for the idle timeout.
 */
export function DrivePanel({ snapshot }: { snapshot: DesktopSnapshot }) {
  const store = useTerminalStore();
  const found = store.session(snapshot.id);
  const session = found instanceof DesktopSession ? found : undefined;
  const { sessionId } = snapshot;
  const [request, setRequest] = useState<Request>({ path: "/", n: 0 });
  const [listed, setListed] = useState<Listed | null>(null);
  const [folder, setFolder] = useState<DriveFolder | null>(null);
  const [asking, setAsking] = useState<Asking[]>([]);
  const input = useRef<HTMLInputElement>(null);
  // The folder the table shows now, for uploads that end after the person moved on.
  const shownPath = useRef<string | null>(null);

  useEffect(() => {
    if (sessionId === null) return;
    let live = true;
    listDrive(sessionId, request.path).then(
      (shown) => {
        if (!live) return;
        shownPath.current = shown.path;
        setFolder(shown);
        setListed({ n: request.n, error: null });
        session?.touch();
      },
      (e: unknown) => {
        if (live) setListed({ n: request.n, error: detailOf(e) });
      },
    );
    return () => {
      live = false;
    };
  }, [sessionId, request, session]);

  if (sessionId === null || session === undefined) {
    return (
      <Panel>
        <p className="text-sm text-muted-foreground">{driveErrorText("not_live")}</p>
      </Panel>
    );
  }

  const loading = listed?.n !== request.n;
  const error = loading ? null : listed.error;
  const blocked = error !== null && BLOCKING.has(error);
  const id = sessionId;
  const transfers = session.transfers;

  function go(path: string) {
    setRequest((r) => ({ path, n: r.n + 1 }));
  }

  function upload(file: File, to: string, replace: boolean) {
    void transfers.upload(file, to, replace, folder?.max_bytes).then((item) => {
      if (item.detail === "exists") {
        transfers.dismiss(item.id);
        setAsking((queue) => [...queue, { file, folder: to }]);
      } else if (shownPath.current === to) {
        go(to);
      }
    });
  }

  const asked = asking[0];

  return (
    <Panel>
      <nav aria-label="Folder" className="flex flex-wrap items-center gap-1 text-sm">
        {crumbs(folder?.path ?? request.path).map((crumb, i, all) => (
          <Fragment key={crumb.path}>
            {i > 0 && <span className="text-muted-foreground">/</span>}
            {i === all.length - 1 ? (
              <span aria-current="page" className="font-mono">
                {crumb.name}
              </span>
            ) : (
              <button type="button" className="font-mono hover:underline" onClick={() => go(crumb.path)}>
                {crumb.name}
              </button>
            )}
          </Fragment>
        ))}
      </nav>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" onClick={() => go(folder?.path ?? request.path)}>
          Refresh
        </Button>
        {!blocked && folder !== null && (
          <>
            <Button type="button" size="sm" onClick={() => input.current?.click()}>
              Upload
            </Button>
            <input
              ref={input}
              type="file"
              multiple
              hidden
              aria-label="Files to upload"
              onChange={(e) => {
                for (const file of Array.from(e.target.files ?? [])) upload(file, folder.path, false);
                e.target.value = "";
              }}
            />
          </>
        )}
      </div>
      {loading && folder === null && (
        <div role="status" aria-label="Loading the drive" className="space-y-2">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-full" />
        </div>
      )}
      {blocked && <p className="rounded-md border px-3 py-2 text-sm">{driveErrorText(error)}</p>}
      {error !== null && !blocked && <Alert variant="destructive">{driveErrorText(error)}</Alert>}
      {!blocked && folder !== null && (
        <FolderTable
          folder={folder}
          busy={loading}
          sessionId={id}
          onOpen={(entry) => go(joinPath(folder.path, entry.name))}
          onDownload={() => session.touch()}
        />
      )}
      <TransferList transfers={transfers} />
      <p className="text-sm text-muted-foreground">
        {`Inside Windows this is the drive ${DRIVE_NAME}. It is emptied when the session ends.`}
      </p>
      {asked !== undefined && (
        <ReplaceDialog
          key={asking.length}
          name={asked.file.name}
          onReplace={() => {
            upload(asked.file, asked.folder, true);
            setAsking((queue) => queue.slice(1));
          }}
          onClose={() => setAsking((queue) => queue.slice(1))}
        />
      )}
    </Panel>
  );
}

function Panel({ children }: { children: ReactNode }) {
  return (
    <section
      aria-label="Shared drive"
      className="flex min-h-0 flex-col gap-2 overflow-auto rounded-lg border bg-card p-3 lg:w-[28rem]"
    >
      {children}
    </section>
  );
}

type TableProps = {
  folder: DriveFolder;
  busy: boolean;
  sessionId: string;
  onOpen: (entry: DriveEntry) => void;
  onDownload: () => void;
};

/** The entries of a folder: a folder opens, a file downloads by its link. */
function FolderTable({ folder, busy, sessionId, onOpen, onDownload }: TableProps) {
  return (
    <div aria-busy={busy || undefined}>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Size</TableHead>
            <TableHead>Modified</TableHead>
            <TableHead>
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {folder.entries.map((entry) => {
            const Icon = entry.kind === "folder" ? FolderIcon : entry.kind === "link" ? LinkIcon : FileIcon;
            const label = (
              <>
                <Icon aria-hidden className="size-4 shrink-0" />
                <span className="truncate font-mono">{entry.name}</span>
              </>
            );
            return (
              <TableRow key={entry.name}>
                <TableCell className="max-w-48">
                  {entry.kind === "folder" ? (
                    <button
                      type="button"
                      aria-label={`Open ${entry.name}`}
                      className="flex max-w-full items-center gap-1.5 text-left hover:underline"
                      onClick={() => onOpen(entry)}
                    >
                      {label}
                    </button>
                  ) : (
                    <span className="flex items-center gap-1.5">{label}</span>
                  )}
                </TableCell>
                <TableCell className="tabular-nums">{entry.size === null ? "" : formatBytes(entry.size)}</TableCell>
                <TableCell>{entry.modified === null ? "" : formatTime(entry.modified)}</TableCell>
                <TableCell>
                  {entry.kind === "file" && (
                    <div className="flex justify-end">
                      <Button variant="ghost" size="sm" asChild>
                        <a
                          href={driveDownloadHref(sessionId, joinPath(folder.path, entry.name))}
                          download
                          aria-label={`Download ${entry.name}`}
                          onClick={onDownload}
                        >
                          Download
                        </a>
                      </Button>
                    </div>
                  )}
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
      {folder.entries.length === 0 && <p className="px-2 py-4 text-sm text-muted-foreground">This folder is empty.</p>}
    </div>
  );
}
