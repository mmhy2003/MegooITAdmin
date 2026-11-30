"use client";

import { type FormEvent, useRef, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import {
  type Deleted,
  deleteFile,
  type FileEntry,
  fileErrorText,
  joinPath,
  type Renamed,
  renameFile,
  renamedPath,
} from "@/lib/terminal/files";

/** The dialogs of the Files panel (mockup screen 3). Each is shown open, and `onClose` hides it. */

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

type RenameProps = { sessionId: string; path: string; onDone: (renamed: Renamed) => void; onClose: () => void };

/** Renames a file or a folder in its own folder; it never replaces a file. */
export function RenameDialog({ sessionId, path, onDone, onClose }: RenameProps) {
  const name = path.slice(path.lastIndexOf("/") + 1);
  const [value, setValue] = useState(name);
  const [invalid, setInvalid] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const field = useRef<HTMLInputElement>(null);

  function selectStem(e: Event) {
    e.preventDefault();
    const dot = name.lastIndexOf(".");
    field.current?.focus();
    field.current?.setSelectionRange(0, dot > 0 ? dot : name.length);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    const target = renamedPath(path, value);
    setInvalid(target === null);
    setError(null);
    if (target === null) return;
    setBusy(true);
    try {
      onDone(await renameFile(sessionId, path, target));
    } catch (e) {
      const detail = detailOf(e);
      setError(detail === "exists" ? "A file with this name exists. Renaming never replaces it." : fileErrorText(detail));
    }
    setBusy(false);
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent onOpenAutoFocus={selectStem}>
        <form className="grid gap-4" onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>Rename {name}</DialogTitle>
            <DialogDescription className="font-mono break-all">{path}</DialogDescription>
          </DialogHeader>
          <div className="space-y-2">
            <Label htmlFor="rename-name">Name</Label>
            <Input
              id="rename-name"
              ref={field}
              value={value}
              aria-invalid={invalid || undefined}
              aria-describedby={invalid ? "rename-name-error" : undefined}
              onChange={(e) => setValue(e.target.value)}
            />
            {invalid && (
              <p id="rename-name-error" className="text-sm text-destructive">
                Enter a name without /
              </p>
            )}
          </div>
          {error && <Alert variant="destructive">{error}</Alert>}
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline">
                Cancel
              </Button>
            </DialogClose>
            <Button type="submit" disabled={busy || value === name}>
              Rename
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

type DeleteProps = {
  sessionId: string;
  entry: FileEntry;
  folder: string;
  onDone: (deleted: Deleted) => void;
  onClose: () => void;
};

/** Deletes a file, a link or an empty folder, after the person says yes. */
export function DeleteDialog({ sessionId, entry, folder, onDone, onClose }: DeleteProps) {
  const path = joinPath(folder, entry.name);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      onDone(await deleteFile(sessionId, path));
    } catch (e) {
      setError(fileErrorText(detailOf(e)));
    }
    setBusy(false);
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Delete {entry.name}?</DialogTitle>
          <DialogDescription className="font-mono break-all">{path}</DialogDescription>
        </DialogHeader>
        {entry.kind === "folder" && <p className="text-sm">Only an empty folder can be deleted.</p>}
        {entry.kind === "file" && (
          <p className="text-sm text-muted-foreground">Its SHA-256 is computed and recorded first.</p>
        )}
        {error && <Alert variant="destructive">{error}</Alert>}
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">Cancel</Button>
          </DialogClose>
          <Button variant="destructive" disabled={busy} onClick={remove}>
            Delete
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

type ReplaceProps = { name: string; onReplace: () => void; onClose: () => void };

/** Asks before an upload replaces a file of the same name. */
export function ReplaceDialog({ name, onReplace, onClose }: ReplaceProps) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Replace {name}?</DialogTitle>
          <DialogDescription>{name} exists here. Replace it?</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">Cancel</Button>
          </DialogClose>
          <Button onClick={onReplace}>Replace</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
