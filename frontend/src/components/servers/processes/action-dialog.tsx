"use client";

import { useState, type ReactNode } from "react";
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
import { ACTIONS, changePriority, doneText, refusalText, sendSignal, type Action } from "@/lib/processes/actions";
import { formatStarted, labelText } from "@/lib/processes/format";
import type { ProcessRow } from "@/lib/processes/socket";
import { keyOf } from "@/lib/processes/view";
import type { Server } from "@/lib/servers";
import { cn } from "@/lib/utils";

/** The longest reason the backend keeps. */
const MAX_REASON = 500;
const LOWEST = -20;
const HIGHEST = 19;

type Props = {
  server: Server;
  row: ProcessRow;
  action: Action;
  /** The server's group asks for a reason before End, Kill and STOP. */
  requireReason: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Hears the line to show once the action was carried out; the dialog has closed by then. */
  onDone: (line: string) => void;
};

/**
 * Asks before an action on one process, showing the whole command line so the person sees what they act on. The
 * request carries the process's start time, so a PID that now belongs to another process is refused, not signalled.
 */
export function ActionDialog({ server, row, action, requireReason, open, onOpenChange, onDone }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the process and action, and unmounted when closed, so an earlier reason or refusal is gone. */}
        <Confirm
          key={`${keyOf(row)}:${action}`}
          server={server}
          row={row}
          action={action}
          requireReason={requireReason}
          onDone={(line) => {
            onOpenChange(false);
            onDone(line);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

function Field({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{title}</dt>
      <dd className="truncate">{children}</dd>
    </div>
  );
}

function Confirm({ server, row, action, requireReason, onDone }: Omit<Props, "open" | "onOpenChange">) {
  const shown = ACTIONS[action];
  const required = requireReason && shown.needsReason;
  const [reason, setReason] = useState("");
  const [nice, setNice] = useState(String(row.nice));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const trimmed = reason.trim();
  const tooLong = trimmed.length > MAX_REASON;
  const priority = Number(nice);
  const badPriority =
    action === "priority" &&
    (nice.trim() === "" || !Number.isInteger(priority) || priority < LOWEST || priority > HIGHEST);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      const body = { start: row.start, reason: trimmed || null };
      const done =
        action === "priority"
          ? await changePriority(server.id, row.pid, { ...body, priority })
          : await sendSignal(server.id, row.pid, { ...body, signal: action });
      onDone(doneText(action, done.name, done.pid, done.at, action === "priority" ? priority : undefined));
      return;
    } catch (e) {
      setError(refusalText(e instanceof ApiError ? e.detail : "error", row.pid));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{shown.title}</DialogTitle>
        <DialogDescription>{shown.what}</DialogDescription>
      </DialogHeader>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
        <Field title="Name">{row.name}</Field>
        <Field title="PID">
          <span className="font-mono tabular-nums">{row.pid}</span>
        </Field>
        <Field title="User">{row.user}</Field>
        <Field title="Started">{formatStarted(row.started_at)}</Field>
        <Field title="Belongs to">{labelText(row.label)}</Field>
      </dl>
      <div className="flex flex-col gap-1">
        <h4 className="text-xs text-muted-foreground">Command line</h4>
        <p className="max-h-40 overflow-y-auto font-mono text-xs break-all whitespace-pre-wrap">{row.cmdline}</p>
      </div>
      {action === "priority" && (
        <div className="space-y-2">
          <Label htmlFor="action-priority">Priority (nice)</Label>
          <Input
            id="action-priority"
            type="number"
            min={LOWEST}
            max={HIGHEST}
            step={1}
            aria-invalid={badPriority || undefined}
            aria-describedby="action-priority-hint"
            className="w-28"
            value={nice}
            onChange={(e) => setNice(e.target.value)}
          />
          <p
            id="action-priority-hint"
            className={cn("text-sm", badPriority ? "text-destructive" : "text-muted-foreground")}
          >
            A whole number from {LOWEST} to {HIGHEST}.
          </p>
        </div>
      )}
      <div className="space-y-2">
        <Label htmlFor="action-reason">{required ? "Reason (required)" : "Reason (optional)"}</Label>
        <textarea
          id="action-reason"
          rows={3}
          aria-describedby="action-reason-hint"
          aria-invalid={tooLong || undefined}
          className={cn(
            "w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs transition-[color,box-shadow] outline-none placeholder:text-muted-foreground md:text-sm dark:bg-input/30",
            "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
            "aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40",
          )}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <div id="action-reason-hint" className="flex justify-between gap-2 text-sm">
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
          variant={action === "TERM" || action === "KILL" ? "destructive" : "default"}
          disabled={busy || tooLong || badPriority || (required && trimmed === "")}
          onClick={confirm}
        >
          {shown.button}
        </Button>
      </DialogFooter>
    </>
  );
}
