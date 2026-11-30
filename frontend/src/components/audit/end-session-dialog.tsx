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
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { type RemoteSession, terminateSession } from "@/lib/remote-sessions";
import { cn } from "@/lib/utils";

/** The longest note the backend keeps. */
const MAX_REASON = 500;

type Props = {
  session: RemoteSession | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onEnded: () => void;
};

/** Asks the Owner before ending a live terminal session, with an optional note the person sees. */
export function EndSessionDialog({ session, open, onOpenChange, onEnded }: Props) {
  return (
    <Dialog open={open && session !== null} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the session, and unmounted when closed, so an earlier note or refusal does not linger. */}
        {session && <EndConfirm key={session.id} session={session} onEnded={onEnded} />}
      </DialogContent>
    </Dialog>
  );
}

function EndConfirm({ session, onEnded }: { session: RemoteSession; onEnded: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const tooLong = reason.trim().length > MAX_REASON;

  async function end() {
    setBusy(true);
    setError(null);
    try {
      await terminateSession(session.id, reason.trim() || null);
      onEnded();
    } catch (e) {
      const detail = e instanceof ApiError ? e.detail : "error";
      setError(detail === "not_live" ? "This session has already ended." : messageFor(detail));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>End this session?</DialogTitle>
        <DialogDescription>
          The terminal of {session.user_name} on {session.server_name} closes at once. They see that an Owner ended
          it, with your note.
        </DialogDescription>
      </DialogHeader>
      <div className="space-y-2">
        <Label htmlFor="end-reason">Reason (optional)</Label>
        <textarea
          id="end-reason"
          rows={3}
          aria-describedby="end-reason-hint"
          aria-invalid={tooLong || undefined}
          className={cn(
            "w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs transition-[color,box-shadow] outline-none placeholder:text-muted-foreground md:text-sm dark:bg-input/30",
            "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
            "aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40",
          )}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <div id="end-reason-hint" className="flex justify-between gap-2 text-sm">
          <span className="text-destructive">{tooLong && `At most ${MAX_REASON} characters.`}</span>
          <span className={tooLong ? "text-destructive" : "text-muted-foreground"}>
            {reason.trim().length} / {MAX_REASON}
          </span>
        </div>
      </div>
      {error && <Alert variant="destructive">{error}</Alert>}
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline">Cancel</Button>
        </DialogClose>
        <Button variant="destructive" disabled={busy || tooLong} onClick={end}>
          End session
        </Button>
      </DialogFooter>
    </>
  );
}
