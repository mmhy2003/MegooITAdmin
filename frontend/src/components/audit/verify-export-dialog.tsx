"use client";

import { CheckIcon, TriangleAlertIcon, XIcon } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import {
  type AuditOptions, type ExportCheck, type ExportManifest, type VerifyResult, readOptions, verifyExport,
} from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";

const LABELS: Record<ExportCheck["name"], string> = {
  signature: "Signature",
  file: "Events file",
  count: "Number of events",
  range: "First and last event",
  hashes: "Every event's hash",
};

type Props = { open: boolean; onOpenChange: (open: boolean) => void };

/** Checks an uploaded package against its manifest, and shows each of the five checks. */
export function VerifyExportDialog({ open, onOpenChange }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Verify an export</DialogTitle>
          <DialogDescription>
            Checks that a package is complete and unchanged: its signature, its events file and the events it holds.
          </DialogDescription>
        </DialogHeader>
        {/* Unmounted when closed, so each opening starts with no file and no earlier result. */}
        <VerifyForm />
      </DialogContent>
    </Dialog>
  );
}

function VerifyForm() {
  const id = useId();
  const [file, setFile] = useState<File | null>(null);
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [options, setOptions] = useState<AuditOptions | null>(null);

  useEffect(() => {
    readOptions().then(setOptions, () => setOptions(null));
  }, []);

  function choose(chosen: File | null) {
    setFile(chosen);
    setResult(null);
    setError(null);
  }

  async function check() {
    if (file === null) return;
    setChecking(true);
    setError(null);
    try {
      setResult(await verifyExport(file));
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setChecking(false);
  }

  return (
    <>
      <div className="grid gap-2">
        <Label htmlFor={`${id}-file`}>Export package</Label>
        <Input id={`${id}-file`} type="file" accept=".zip,application/zip"
          onChange={(e) => choose(e.target.files?.[0] ?? null)} />
      </div>
      <Button className="self-end" disabled={file === null || checking} onClick={check}>
        Verify
      </Button>
      {error && <Alert variant="destructive">{error}</Alert>}
      {result && <Outcome result={result} options={options} />}
    </>
  );
}

function Outcome({ result, options }: { result: VerifyResult; options: AuditOptions | null }) {
  const signed = result.checks.find((c) => c.name === "signature")?.ok ?? false;
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="font-semibold">
        {result.ok ? "This export is complete and unchanged." : "This export does not match its manifest."}
      </p>
      <ul aria-label="Checks" className="flex flex-col gap-2">
        {result.checks.map((c) => (
          <li key={c.name} className="grid grid-cols-[auto_1fr] items-start gap-x-2">
            {c.ok
              ? <CheckIcon role="img" aria-label="Passed" className="mt-0.5 size-4 text-green-ink" />
              : <XIcon role="img" aria-label="Failed" className="mt-0.5 size-4 text-pink-ink" />}
            <span className="font-medium">{LABELS[c.name]}</span>
            <span className="col-start-2 break-words text-muted-foreground">{c.detail}</span>
          </li>
        ))}
      </ul>
      {!signed && (
        <Alert className="border-amber text-amber-ink">
          <TriangleAlertIcon aria-hidden />
          <AlertDescription className="text-amber-ink">
            The manifest is not signed by this platform&apos;s key: what it states below cannot be trusted.
          </AlertDescription>
        </Alert>
      )}
      {result.manifest && <ManifestSummary manifest={result.manifest} options={options} />}
    </div>
  );
}

/** The name an ID filter has today, or the ID when it no longer names anything the reader sees. */
function filterText(key: string, value: unknown, options: AuditOptions | null): string {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  const named = key === "person" ? options?.people : key === "server" ? options?.servers
    : key === "group" ? options?.groups : undefined;
  return named?.find((o) => o.id === text)?.name ?? text;
}

function ManifestSummary({ manifest, options }: { manifest: ExportManifest; options: AuditOptions | null }) {
  const { chain } = manifest;
  return (
    <div className="flex flex-col gap-1 border-t pt-3 break-words">
      <p>Exported by {manifest.exported_by.name} at {manifest.exported_at}</p>
      {manifest.reason && <p className="text-muted-foreground">{manifest.reason}</p>}
      <p>{manifest.events.count} events</p>
      {chain.first && chain.last
        ? <p>events #{chain.first.seq} to #{chain.last.seq}, chain head #{chain.head.seq}</p>
        : <p>chain head #{chain.head.seq}</p>}
      <ul className="font-mono text-xs text-muted-foreground">
        {Object.entries(manifest.filters).map(([key, value]) => (
          <li key={key}>{key}: {filterText(key, value, options)}</li>
        ))}
      </ul>
    </div>
  );
}
