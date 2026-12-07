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
import { deleteSecret, type Secret } from "@/lib/secrets";

type Props = {
  secret: Secret | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted: () => void;
  /** The secret no longer exists, or the person no longer sees it. */
  onGone: () => void;
};

/** Says what deleting a secret takes with it, then deletes it; it asks once, without typing the name. */
export function DeleteSecretDialog({ secret, open, onOpenChange, onDeleted, onGone }: Props) {
  return (
    <Dialog open={open && secret !== null} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the secret, and unmounted when closed, so an earlier refusal does not linger. */}
        {secret && <DeleteConfirm key={secret.id} secret={secret} onDeleted={onDeleted} onGone={onGone} />}
      </DialogContent>
    </Dialog>
  );
}

function DeleteConfirm({ secret, onDeleted, onGone }: { secret: Secret; onDeleted: () => void; onGone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await deleteSecret(secret.id);
      onDeleted();
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) onGone();
      else setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Delete {secret.name}?</DialogTitle>
        <DialogDescription>
          Its value, its allowed servers and its usage log are deleted. The audit log keeps its events.
        </DialogDescription>
      </DialogHeader>
      {error && <Alert variant="destructive">{error}</Alert>}
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline">Cancel</Button>
        </DialogClose>
        <Button variant="destructive" disabled={busy} onClick={remove}>
          Delete secret
        </Button>
      </DialogFooter>
    </>
  );
}
