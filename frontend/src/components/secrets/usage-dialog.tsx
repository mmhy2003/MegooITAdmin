"use client";

import { useEffect, useRef, useState } from "react";
import { formatTime } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { secretUsage, type Secret, type UsagePage } from "@/lib/secrets";

type Props = {
  secret: Secret | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The secret no longer exists, or the person no longer sees it. */
  onGone: () => void;
};

/** Keeps the first row of each use, in case new uses shifted one onto the next page meanwhile. */
function joined(pages: UsagePage[]): UsagePage {
  const seen = new Set<string>();
  const items = pages.flatMap((p) => p.items).filter((row) => !seen.has(row.id) && seen.add(row.id));
  return { items, has_more: pages[pages.length - 1].has_more };
}

/** The uses of one secret, newest first: when, on which server and by which tool. */
export function UsageDialog({ secret, open, onOpenChange, onGone }: Props) {
  return (
    <Dialog open={open && secret !== null} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        {secret && <UsageLog key={secret.id} secret={secret} onGone={onGone} />}
      </DialogContent>
    </Dialog>
  );
}

function UsageLog({ secret, onGone }: { secret: Secret; onGone: () => void }) {
  const [log, setLog] = useState<UsagePage | null>(null);
  const [pages, setPages] = useState(1);
  const [error, setError] = useState<string | null>(null);
  // The latest onGone, so the first read runs once per secret and not on every parent render.
  const gone = useRef(onGone);
  useEffect(() => {
    gone.current = onGone;
  }, [onGone]);

  function failed(e: unknown) {
    if (e instanceof ApiError && e.status === 404) gone.current();
    else setError(messageFor(e instanceof ApiError ? e.detail : "error"));
  }

  useEffect(() => {
    let live = true;
    secretUsage(secret.id, 1).then(
      (first) => live && setLog(first),
      (e: unknown) => live && failed(e),
    );
    return () => {
      live = false;
    };
  }, [secret.id]);

  function more() {
    const next = pages + 1;
    secretUsage(secret.id, next).then(
      (answer) => {
        setLog((shown) => shown && joined([shown, answer]));
        setPages(next);
        setError(null);
      },
      (e: unknown) => failed(e),
    );
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Usage log of {secret.name}</DialogTitle>
        <DialogDescription>Each time a command opened its value, newest first.</DialogDescription>
      </DialogHeader>
      <div className="grid gap-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        {log &&
          (log.items.length === 0 ? (
            <p className="text-sm text-muted-foreground">Not used yet.</p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>When</TableHead>
                  <TableHead>Server</TableHead>
                  <TableHead>Tool</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {log.items.map((use) => (
                  <TableRow key={use.id}>
                    <TableCell>{formatTime(use.used_at)}</TableCell>
                    <TableCell>{use.server_id === null ? `${use.server_name} (removed)` : use.server_name}</TableCell>
                    <TableCell className="font-mono">{use.tool ?? "—"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          ))}
        {log?.has_more && (
          <Button variant="outline" className="w-fit" onClick={more}>
            More
          </Button>
        )}
        <p className="text-sm text-muted-foreground">The command and who approved it are in the audit log.</p>
      </div>
    </>
  );
}
