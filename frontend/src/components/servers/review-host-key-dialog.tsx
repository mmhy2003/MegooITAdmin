"use client";

import { useState } from "react";
import { formatTime } from "@/components/profile/profile-page";
import { compareText, keyNoun } from "@/components/servers/host-key-dialog";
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
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { fingerprintCommand, type Server } from "@/lib/servers";

type Props = {
  server: Server;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDone: (server: Server) => void;
  onStale: () => void;
};

/** Refusals that mean the page no longer shows the server as it is. */
const STALE = new Set(["stale_host_key", "host_key_not_changed", "not_an_ssh_server"]);

/**
 * Shows the pinned and the presented host key (or certificate), then accepts the new one with a reason or keeps the
 * pinned one.
 */
export function ReviewHostKeyDialog({ server, open, onOpenChange, onDone, onStale }: Props) {
  const noun = keyNoun(server);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            Review the {noun} of {server.name}
          </DialogTitle>
          <DialogDescription>Connections to the server stay blocked until its {noun} is reviewed.</DialogDescription>
        </DialogHeader>
        {/* Unmounted when closed, so each review starts without a reason or an error. */}
        <ReviewForm server={server} onDone={onDone} onStale={onStale} />
      </DialogContent>
    </Dialog>
  );
}

type FormProps = {
  server: Server;
  onDone: (server: Server) => void;
  onStale: () => void;
};

function ReviewForm({ server, onDone, onStale }: FormProps) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const offered = server.host_key_offered;
  const certificate = keyNoun(server) === "certificate";
  // "Pinned key" and "Presented key" for SSH; the certificate's own words for a Windows server.
  const word = certificate ? "certificate" : "key";

  async function review(request: () => Promise<Server>) {
    setBusy(true);
    setError(null);
    try {
      onDone(await request());
    } catch (e) {
      const detail = e instanceof ApiError ? e.detail : "error";
      const status = e instanceof ApiError ? e.status : 0;
      setError(messageFor(detail));
      if (status === 403 || status === 404 || (status === 409 && STALE.has(detail))) onStale();
    }
    setBusy(false);
  }

  function keep() {
    return review(() => apiFetch<Server>(`/servers/${server.id}/host-key/keep`, { method: "POST" }));
  }

  function accept() {
    if (offered === null) return;
    return review(() =>
      apiFetch<Server>(`/servers/${server.id}/host-key`, {
        method: "PUT",
        body: { fingerprint: offered.fingerprint, reason },
      }),
    );
  }

  return (
    <>
      {error && <Alert variant="destructive">{error}</Alert>}
      <div className="space-y-4">
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-muted-foreground">Pinned {word}</dt>
          <dd className="font-mono break-all">{server.host_key_fingerprint}</dd>
          {server.certificate && (
            <>
              <dt className="text-muted-foreground">Subject</dt>
              <dd className="break-all">{server.certificate.subject}</dd>
              <dt className="text-muted-foreground">Expires</dt>
              <dd>{formatTime(server.certificate.not_after)}</dd>
            </>
          )}
          <dt className="text-muted-foreground">Presented {word}</dt>
          {offered ? (
            <dd className="font-mono break-all">{offered.fingerprint}</dd>
          ) : (
            <dd>Could not be read</dd>
          )}
        </dl>
        {certificate && (
          <div className="space-y-1 text-sm">
            <p>{compareText("x509")}</p>
            <code className="block rounded bg-muted px-2 py-1 font-mono break-all">{fingerprintCommand("x509")}</code>
          </div>
        )}
        {offered && (
          <div className="space-y-2">
            <Label htmlFor="host-key-reason">Why you accept the new {word}</Label>
            <Input id="host-key-reason" value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
        )}
      </div>
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline">Cancel</Button>
        </DialogClose>
        <Button variant="outline" disabled={busy} onClick={keep}>
          Keep the pinned {word}
        </Button>
        {offered && (
          <Button disabled={busy || reason.trim() === ""} onClick={accept}>
            Accept the new {word}
          </Button>
        )}
      </DialogFooter>
    </>
  );
}
