"use client";

import { FileIcon, FolderIcon, LinkIcon } from "lucide-react";
import { type DragEvent, type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { formatTime } from "@/components/profile/profile-page";
import { DeleteDialog, RenameDialog, ReplaceDialog } from "@/components/terminal/file-dialogs";
import { FileEditorDialog } from "@/components/terminal/file-editor-dialog";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { TransferList } from "@/components/terminal/transfer-list";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApiError } from "@/lib/api";
import {
  type FileEntry,
  fileErrorText,
  type Folder,
  formatBytes,
  joinPath,
  listFolder,
  opensAs,
  startDownload,
} from "@/lib/terminal/files";
import type { SessionSnapshot } from "@/lib/terminal/session";

/** Refusals of a listing that leave the panel nothing to show or do. */
const BLOCKING = new Set(["file_transfer_off", "not_live", "sftp_unavailable"]);

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

/** A listing asked for; `n` tells two asks of the same path apart. Without `path`, the home folder. */
type Request = { path: string | undefined; n: number };
type Listed = { n: number; error: string | null };
/** The dialog shown over the panel, if any. */
type Open = { kind: "editor" | "rename"; path: string } | { kind: "delete"; entry: FileEntry; folder: string };

/**
 * The Files panel of a live terminal (mockup screens 1 and 4): browse the server as the terminal's account, and
 * upload, download, edit, rename and delete over its SFTP. The backend checks File transfer on every request.
 */
export function FilesPanel({ snapshot }: { snapshot: SessionSnapshot }) {
  const session = useTerminalStore().terminal(snapshot.id);
  const { sessionId } = snapshot;
  const [request, setRequest] = useState<Request>({ path: undefined, n: 0 });
  const [listed, setListed] = useState<Listed | null>(null);
  const [folder, setFolder] = useState<Folder | null>(null);
  const [pathField, setPathField] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<Open | null>(null);
  // Dropped files whose name exists here, asked about one at a time, with the folder they go to.
  const [asking, setAsking] = useState<{ files: File[]; folder: string } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  // The folder the table shows now, for uploads that end after the person moved on.
  const shownPath = useRef<string | null>(null);
  const connected = snapshot.state === "connected";

  useEffect(() => {
    if (sessionId === null || !connected) return;
    let live = true;
    listFolder(sessionId, request.path).then(
      (shown) => {
        if (!live) return;
        shownPath.current = shown.path;
        setFolder(shown);
        setPathField(shown.path);
        setListed({ n: request.n, error: null });
        session?.touch();
      },
      (e: unknown) => {
        if (!live) return;
        if (shownPath.current !== null) setPathField(shownPath.current);
        setListed({ n: request.n, error: detailOf(e) });
      },
    );
    return () => {
      live = false;
    };
  }, [sessionId, connected, request, session]);

  if (!connected || sessionId === null || session === undefined) {
    return (
      <Panel>
        <p className="text-sm text-muted-foreground">{fileErrorText("not_live")}</p>
      </Panel>
    );
  }

  const loading = listed?.n !== request.n;
  const error = loading ? null : listed.error;
  const blocked = error !== null && BLOCKING.has(error);
  const errorText = error === null ? null : fileErrorText(error);
  const id = sessionId;
  const transfers = session.transfers;

  function go(path: string | undefined) {
    setActionError(null);
    setRequest((r) => ({ path, n: r.n + 1 }));
  }

  function refresh() {
    go(folder?.path);
  }

  function done() {
    setDialog(null);
    session?.touch();
    refresh();
  }

  async function download(path: string) {
    setActionError(null);
    try {
      await startDownload(id, path);
      session?.touch();
    } catch (e) {
      setActionError(fileErrorText(detailOf(e)));
    }
  }

  function open(entry: FileEntry, at: string) {
    const path = joinPath(at, entry.name);
    const how = opensAs(entry);
    if (how === "folder") go(path);
    else if (how === "editor") setDialog({ kind: "editor", path });
    else if (how === "download") void download(path);
  }

  function upload(file: File, to: string, replace: boolean) {
    void transfers.upload(file, to, replace, folder?.max_bytes).then(() => {
      if (shownPath.current === to) go(to);
    });
  }

  function uploadAll(files: File[]) {
    if (folder === null || files.length === 0) return;
    const names = new Set(folder.entries.map((e) => e.name));
    const existing = files.filter((f) => names.has(f.name));
    for (const file of files) if (!names.has(file.name)) upload(file, folder.path, false);
    if (existing.length > 0) setAsking({ files: existing, folder: folder.path });
  }

  function nextAsk() {
    setAsking((a) => (a === null || a.files.length <= 1 ? null : { ...a, files: a.files.slice(1) }));
  }

  function submitPath(e: FormEvent) {
    e.preventDefault();
    const path = pathField.trim();
    if (path !== "") go(path);
  }

  function drop(e: DragEvent) {
    e.preventDefault();
    uploadAll(Array.from(e.dataTransfer.files));
  }

  return (
    <Panel>
      <form className="flex flex-wrap gap-2" onSubmit={submitPath}>
        <Input
          aria-label="Path"
          className="min-w-0 flex-1 font-mono"
          value={pathField}
          onChange={(e) => setPathField(e.target.value)}
        />
        <Button type="submit" variant="outline" size="sm">
          Go
        </Button>
        {!blocked && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={folder?.parent == null}
            onClick={() => folder?.parent != null && go(folder.parent)}
          >
            Up
          </Button>
        )}
        <Button type="button" variant="outline" size="sm" onClick={refresh}>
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
                uploadAll(Array.from(e.target.files ?? []));
                e.target.value = "";
              }}
            />
          </>
        )}
      </form>
      {actionError !== null && <Alert variant="destructive">{actionError}</Alert>}
      {loading && folder === null && (
        <div role="status" aria-label="Loading files" className="space-y-2">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-full" />
        </div>
      )}
      {blocked && <p className="rounded-md border px-3 py-2 text-sm">{errorText}</p>}
      {errorText !== null && !blocked && <Alert variant="destructive">{errorText}</Alert>}
      {!blocked && folder !== null && (
        <FolderTable
          folder={folder}
          busy={loading}
          onOpen={open}
          onDownload={(entry) => void download(joinPath(folder.path, entry.name))}
          onRename={(entry) => setDialog({ kind: "rename", path: joinPath(folder.path, entry.name) })}
          onDelete={(entry) => setDialog({ kind: "delete", entry, folder: folder.path })}
          onDrop={drop}
        />
      )}
      <TransferList transfers={transfers} />
      {dialog?.kind === "editor" && (
        <FileEditorDialog
          sessionId={id}
          path={dialog.path}
          onClose={() => setDialog(null)}
          onSaved={() => {
            session.touch();
            refresh();
          }}
          onDownload={(path) => void download(path)}
        />
      )}
      {dialog?.kind === "rename" && (
        <RenameDialog sessionId={id} path={dialog.path} onDone={done} onClose={() => setDialog(null)} />
      )}
      {dialog?.kind === "delete" && (
        <DeleteDialog
          sessionId={id}
          entry={dialog.entry}
          folder={dialog.folder}
          onDone={done}
          onClose={() => setDialog(null)}
        />
      )}
      {asking !== null && (
        <ReplaceDialog
          key={asking.files.length}
          name={asking.files[0].name}
          onReplace={() => {
            upload(asking.files[0], asking.folder, true);
            nextAsk();
          }}
          onClose={nextAsk}
        />
      )}
    </Panel>
  );
}

function Panel({ children }: { children: ReactNode }) {
  return (
    <section
      aria-label="Files"
      className="flex min-h-0 flex-col gap-2 overflow-auto rounded-lg border bg-card p-3 lg:w-[28rem]"
    >
      {children}
    </section>
  );
}

type TableProps = {
  folder: Folder;
  busy: boolean;
  onOpen: (entry: FileEntry, folder: string) => void;
  onDownload: (entry: FileEntry) => void;
  onRename: (entry: FileEntry) => void;
  onDelete: (entry: FileEntry) => void;
  onDrop: (e: DragEvent) => void;
};

/** The entries of a folder; files dropped on it are uploaded here. */
function FolderTable({ folder, busy, onOpen, onDownload, onRename, onDelete, onDrop }: TableProps) {
  return (
    <div onDragOver={(e) => e.preventDefault()} onDrop={onDrop} aria-busy={busy || undefined}>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Size</TableHead>
            <TableHead>Modified</TableHead>
            <TableHead>Mode</TableHead>
            <TableHead>
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {folder.entries.map((entry) => (
            <EntryRow
              key={entry.name}
              entry={entry}
              onOpen={() => onOpen(entry, folder.path)}
              onDownload={() => onDownload(entry)}
              onRename={() => onRename(entry)}
              onDelete={() => onDelete(entry)}
            />
          ))}
        </TableBody>
      </Table>
      {folder.entries.length === 0 && <p className="px-2 py-4 text-sm text-muted-foreground">This folder is empty.</p>}
      {folder.truncated && <p className="px-2 py-2 text-sm text-muted-foreground">Showing the first 5,000 entries.</p>}
    </div>
  );
}

type RowProps = {
  entry: FileEntry;
  onOpen: () => void;
  onDownload: () => void;
  onRename: () => void;
  onDelete: () => void;
};

function EntryRow({ entry, onOpen, onDownload, onRename, onDelete }: RowProps) {
  const actionable = entry.kind !== "other" && !entry.broken_name;
  const opens = opensAs(entry);
  const Icon = entry.kind === "folder" ? FolderIcon : entry.kind === "link" ? LinkIcon : FileIcon;
  const label = (
    <>
      <Icon aria-hidden className="size-4 shrink-0" />
      <span className="truncate font-mono">{entry.name}</span>
    </>
  );
  return (
    <TableRow>
      <TableCell className="max-w-48">
        {opens !== null ? (
          <button
            type="button"
            aria-label={`Open ${entry.name}`}
            className="flex max-w-full items-center gap-1.5 text-left hover:underline"
            onClick={onOpen}
          >
            {label}
          </button>
        ) : (
          <span className="flex items-center gap-1.5">{label}</span>
        )}
        {entry.link_target !== null && (
          <span className="block truncate font-mono text-xs text-muted-foreground">{`→ ${entry.link_target}`}</span>
        )}
      </TableCell>
      <TableCell className="tabular-nums">{entry.size === null ? "" : formatBytes(entry.size)}</TableCell>
      <TableCell>{entry.modified === null ? "" : formatTime(entry.modified)}</TableCell>
      <TableCell className="font-mono">{entry.mode === null ? "" : entry.mode.toString(8).padStart(4, "0")}</TableCell>
      <TableCell>
        {actionable ? (
          <div className="flex justify-end gap-1">
            {(opens === "editor" || opens === "download") && (
              <Button variant="ghost" size="sm" aria-label={`Download ${entry.name}`} onClick={onDownload}>
                Download
              </Button>
            )}
            <Button variant="ghost" size="sm" aria-label={`Rename ${entry.name}`} onClick={onRename}>
              Rename
            </Button>
            <Button variant="ghost" size="sm" aria-label={`Delete ${entry.name}`} onClick={onDelete}>
              Delete
            </Button>
          </div>
        ) : (
          <span className="text-sm text-muted-foreground">No actions</span>
        )}
      </TableCell>
    </TableRow>
  );
}
