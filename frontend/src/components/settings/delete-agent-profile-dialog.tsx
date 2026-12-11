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
import type { AgentProfile } from "@/lib/agent-profiles";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";

type Props = {
  profile: AgentProfile | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted: () => void;
};

/** Names an agent profile and says its open sessions end, then deletes it. */
export function DeleteAgentProfileDialog({ profile, open, onOpenChange, onDeleted }: Props) {
  return (
    <Dialog open={open && profile !== null} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the profile, and unmounted when closed, so an earlier refusal does not linger. */}
        {profile && <DeleteConfirm key={profile.id} profile={profile} onDeleted={onDeleted} />}
      </DialogContent>
    </Dialog>
  );
}

function DeleteConfirm({ profile, onDeleted }: { profile: AgentProfile; onDeleted: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await apiFetch<void>(`/agent-profiles/${profile.id}`, { method: "DELETE" });
      onDeleted();
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Delete {profile.name}?</DialogTitle>
        <DialogDescription>
          Open agent sessions using it end at their next message. Their records stay, and so does the audit log.
        </DialogDescription>
      </DialogHeader>
      {error && <Alert variant="destructive">{error}</Alert>}
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline">Cancel</Button>
        </DialogClose>
        <Button variant="destructive" disabled={busy} onClick={remove}>
          Delete profile
        </Button>
      </DialogFooter>
    </>
  );
}
