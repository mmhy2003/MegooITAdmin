"use client";

import { useState, type FormEvent } from "react";
import { ValueField } from "@/components/secrets/secret-dialog";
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
import { messageFor } from "@/lib/auth/messages";
import { rotateSecret, VALUE_RULE, valueProblem, valueRefused, type Secret } from "@/lib/secrets";

type Props = {
  secret: Secret | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRotated: () => void;
  /** The secret no longer exists, or the person no longer sees it. */
  onGone: () => void;
};

/** Replaces a secret's value with a new one, and sets its next rotation date; the old value is never shown. */
export function RotateDialog({ secret, open, onOpenChange, onRotated, onGone }: Props) {
  return (
    <Dialog open={open && secret !== null} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-xl">
        {/* Keyed by the secret, and unmounted when closed, so a typed value never outlives the dialog. */}
        {secret && <RotateForm key={secret.id} secret={secret} onRotated={onRotated} onGone={onGone} />}
      </DialogContent>
    </Dialog>
  );
}

function RotateForm({ secret, onRotated, onGone }: { secret: Secret; onRotated: () => void; onGone: () => void }) {
  const [value, setValue] = useState("");
  const [rotateBy, setRotateBy] = useState(secret.rotate_by ?? "");
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    const found = valueProblem(value);
    setProblem(found);
    if (found) return;
    setBusy(true);
    try {
      await rotateSecret(secret.id, { value, rotate_by: rotateBy || null });
      onRotated();
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) onGone();
      else if (valueRefused(e)) setProblem(VALUE_RULE);
      else setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Rotate the value of {secret.name}</DialogTitle>
        <DialogDescription>The old value is gone at once. Commands that use it get the new one.</DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4" noValidate>
        {error && <Alert variant="destructive">{error}</Alert>}
        <ValueField id="rotate-value" type={secret.type} value={value} problem={problem} onChange={setValue} />
        <div className="space-y-2">
          <Label htmlFor="rotate-next">Next rotation</Label>
          <Input
            id="rotate-next"
            type="date"
            className="w-fit"
            value={rotateBy}
            onChange={(e) => setRotateBy(e.target.value)}
          />
        </div>
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="outline">
              Cancel
            </Button>
          </DialogClose>
          <Button type="submit" disabled={busy}>
            Rotate value
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
