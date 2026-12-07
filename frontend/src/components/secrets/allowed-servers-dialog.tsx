"use client";

import { useState, type FormEvent } from "react";
import { ServerChecklist } from "@/components/secrets/server-checklist";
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
import { setSecretServers, type Secret } from "@/lib/secrets";
import type { Server } from "@/lib/servers";

type Props = {
  secret: Secret | null;
  servers: Server[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
  /** The secret no longer exists, or the person no longer sees it. */
  onGone: () => void;
};

/** Whether `a` and `b` hold the same ids, in any order. */
function sameSet(a: string[], b: string[]): boolean {
  const left = new Set(a);
  const right = new Set(b);
  return left.size === right.size && [...left].every((id) => right.has(id));
}

/** Chooses the whole set of servers a secret is allowed on. */
export function AllowedServersDialog({ secret, servers, open, onOpenChange, onSaved, onGone }: Props) {
  return (
    <Dialog open={open && secret !== null} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        {secret && <ServersForm key={secret.id} secret={secret} servers={servers} onSaved={onSaved} onGone={onGone} />}
      </DialogContent>
    </Dialog>
  );
}

function ServersForm({
  secret,
  servers,
  onSaved,
  onGone,
}: {
  secret: Secret;
  servers: Server[];
  onSaved: () => void;
  onGone: () => void;
}) {
  const [serverIds, setServerIds] = useState(secret.server_ids);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    if (sameSet(serverIds, secret.server_ids)) {
      setError(messageFor("no_change"));
      return;
    }
    setBusy(true);
    try {
      await setSecretServers(secret.id, serverIds);
      onSaved();
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) onGone();
      else setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Servers {secret.name} is allowed on</DialogTitle>
        <DialogDescription>Commands on other servers cannot use it.</DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4" noValidate>
        {error && <Alert variant="destructive">{error}</Alert>}
        <ServerChecklist servers={servers} groupId={secret.group_id} selected={serverIds} onChange={setServerIds} />
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="outline">
              Cancel
            </Button>
          </DialogClose>
          <Button type="submit" disabled={busy}>
            Save
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
