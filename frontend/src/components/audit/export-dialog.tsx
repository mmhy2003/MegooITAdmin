"use client";

import { useId, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ApiError } from "@/lib/api";
import { type ExportFormat, exportEvents } from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";
import { saveBlob } from "@/lib/save-blob";
import { cn } from "@/lib/utils";

/** The longest reason the backend keeps. */
const MAX_REASON = 500;
const FORMATS: [ExportFormat, string][] = [["csv", "CSV"], ["jsonl", "JSON Lines"]];

type Props = { open: boolean; onOpenChange: (open: boolean) => void; query: () => URLSearchParams };

/**
 * Downloads the events a search finds as one signed package. `query` is asked for when the export starts, so
 * "Today" ends at that moment.
 */
export function ExportDialog({ open, onOpenChange, query }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Export these events</DialogTitle>
          <DialogDescription>
            A package with the events file, a manifest that states what it holds, and the manifest&apos;s signature.
          </DialogDescription>
        </DialogHeader>
        {/* Unmounted when closed, so each opening starts with the defaults and no earlier result. */}
        <ExportForm query={query} />
      </DialogContent>
    </Dialog>
  );
}

function ExportForm({ query }: { query: () => URLSearchParams }) {
  const id = useId();
  const [format, setFormat] = useState<ExportFormat>("jsonl");
  const [reason, setReason] = useState("");
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  async function start() {
    setPreparing(true);
    setError(null);
    try {
      const { blob, name } = await exportEvents(query(), { format, reason: reason.trim() || null });
      saveBlob(blob, name);
      setSaved(name);
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setPreparing(false);
  }

  if (saved !== null) {
    return (
      <>
        <p className="text-sm break-all">Saved {saved}.</p>
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">Close</Button>
          </DialogClose>
        </DialogFooter>
      </>
    );
  }

  return (
    <>
      <div className="grid gap-2">
        <Label id={`${id}-format`}>Format</Label>
        <RadioGroup aria-labelledby={`${id}-format`} value={format} onValueChange={(v) => setFormat(v as ExportFormat)}
          className="flex flex-wrap gap-4">
          {FORMATS.map(([f, label]) => (
            <div key={f} className="flex items-center gap-2">
              <RadioGroupItem id={`${id}-format-${f}`} value={f} />
              <Label htmlFor={`${id}-format-${f}`} className="font-normal">{label}</Label>
            </div>
          ))}
        </RadioGroup>
      </div>
      <div className="grid gap-2">
        <Label htmlFor={`${id}-reason`}>Reason (optional)</Label>
        <textarea
          id={`${id}-reason`}
          rows={3}
          maxLength={MAX_REASON}
          className={cn(
            "w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs",
            "transition-[color,box-shadow] outline-none placeholder:text-muted-foreground md:text-sm dark:bg-input/30",
            "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
          )}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
      <p className="text-sm text-muted-foreground">
        The export holds the events these filters find, oldest first, at most 100,000. A larger search is refused:
        narrow the filters.
      </p>
      {error && <Alert variant="destructive">{error}</Alert>}
      <DialogFooter>
        <Button disabled={preparing} onClick={start}>
          {preparing ? "Preparing the export…" : "Export"}
        </Button>
      </DialogFooter>
    </>
  );
}
