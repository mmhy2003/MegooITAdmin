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
import { memberOf, refusalText, type ActionDone } from "@/lib/workloads";
import { cn } from "@/lib/utils";

/** The longest reason the backend keeps. */
const MAX_REASON = 500;

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Such as "Stop nginx.service?". */
  title: string;
  /** What the verb does. */
  what: string;
  /** The verb's button, such as "Stop". */
  button: string;
  destructive: boolean;
  /** The server's group asks for a reason and the verb is one that needs it. */
  reasonRequired: boolean;
  /** What the person acts on, such as the unit's state or the container's image. */
  facts: { label: string; value: string }[];
  /** The unit or container a refusal names. */
  targetName: string;
  send: (reason: string | null) => Promise<ActionDone>;
  /** Hears what the backend answered once the verb was sent; the dialog has closed by then. */
  onDone: (done: ActionDone) => void;
};

/** Asks before a verb on one unit or container, with a reason, and shows why the backend refused it. */
export function ConfirmDialog({ open, onOpenChange, onDone, ...rest }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the target and verb, and unmounted when closed, so an earlier reason or refusal is gone. */}
        <Confirm
          key={`${rest.targetName}:${rest.title}`}
          {...rest}
          onDone={(done) => {
            onOpenChange(false);
            onDone(done);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

function Confirm({
  title,
  what,
  button,
  destructive,
  reasonRequired,
  facts,
  targetName,
  send,
  onDone,
}: Omit<Props, "open" | "onOpenChange">) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const trimmed = reason.trim();
  const tooLong = trimmed.length > MAX_REASON;

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      onDone(await send(trimmed || null));
      return;
    } catch (e) {
      const refused = e instanceof ApiError;
      setError(refusalText(refused ? e.detail : "error", targetName, refused ? memberOf(e) : null));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{what}</DialogDescription>
      </DialogHeader>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
        {facts.map((fact) => (
          <div key={fact.label} className="min-w-0">
            <dt className="text-xs text-muted-foreground">{fact.label}</dt>
            <dd className="truncate">{fact.value}</dd>
          </div>
        ))}
      </dl>
      <div className="space-y-2">
        <Label htmlFor="confirm-reason">{reasonRequired ? "Reason (required)" : "Reason (optional)"}</Label>
        <textarea
          id="confirm-reason"
          rows={3}
          aria-describedby="confirm-reason-hint"
          aria-invalid={tooLong || undefined}
          className={cn(
            "w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs transition-[color,box-shadow] outline-none placeholder:text-muted-foreground md:text-sm dark:bg-input/30",
            "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
            "aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40",
          )}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <div id="confirm-reason-hint" className="flex justify-between gap-2 text-sm">
          <span className="text-destructive">{tooLong && `At most ${MAX_REASON} characters.`}</span>
          <span className={tooLong ? "text-destructive" : "text-muted-foreground"}>
            {trimmed.length} / {MAX_REASON}
          </span>
        </div>
      </div>
      {error && <Alert variant="destructive">{error}</Alert>}
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline">Cancel</Button>
        </DialogClose>
        <Button
          variant={destructive ? "destructive" : "default"}
          disabled={busy || tooLong || (reasonRequired && trimmed === "")}
          onClick={confirm}
        >
          {button}
        </Button>
      </DialogFooter>
    </>
  );
}
