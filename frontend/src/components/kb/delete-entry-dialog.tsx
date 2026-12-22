"use client";

import { useState } from "react";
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
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { deleteEntry, type KbEntry } from "@/lib/kb/api";

type Props = {
  entry: Pick<KbEntry, "id" | "title" | "current_version">;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted: () => void;
};

/** Asks once before deleting an entry and all its versions for good, then deletes it. */
export function DeleteEntryDialog({ entry, open, onOpenChange, onDeleted }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the entry, and unmounted when closed, so an earlier refusal does not linger. */}
        <DeleteConfirm key={entry.id} entry={entry} onDeleted={onDeleted} />
      </DialogContent>
    </Dialog>
  );
}

function DeleteConfirm({ entry, onDeleted }: Pick<Props, "entry" | "onDeleted">) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Versions are numbered from 1 and never removed one by one, so the current number is their count.
  const versions = entry.current_version;

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await deleteEntry(entry.id);
      onDeleted();
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>
          {`Delete "${entry.title}" and its ${versions} ${versions === 1 ? "version" : "versions"} for good?`}
        </DialogTitle>
        <DialogDescription>Nobody can read it afterwards. The audit log keeps that it was deleted.</DialogDescription>
      </DialogHeader>
      {error && <Alert variant="destructive">{error}</Alert>}
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline">Cancel</Button>
        </DialogClose>
        <Button variant="destructive" disabled={busy} onClick={remove}>
          Delete
        </Button>
      </DialogFooter>
    </>
  );
}
