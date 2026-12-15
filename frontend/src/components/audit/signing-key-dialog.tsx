"use client";

import { DownloadIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ApiError } from "@/lib/api";
import { type ExportKey, readExportKey } from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";
import { saveBlob } from "@/lib/save-blob";

const PEM_NAME = "megooitadmin-audit-export-key.pem";
const DATE_FORMAT = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium" });

/** The key that signs exports, to check a package's signature with openssl. */
export function SigningKeyDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Signing key</DialogTitle>
          <DialogDescription>Every export&apos;s manifest is signed with this key.</DialogDescription>
        </DialogHeader>
        {/* Unmounted when closed, so each opening reads the key again and an earlier refusal does not linger. */}
        <KeyDetails />
      </DialogContent>
    </Dialog>
  );
}

function KeyDetails() {
  const [key, setKey] = useState<ExportKey | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    readExportKey().then(setKey, (e: unknown) => setError(messageFor(e instanceof ApiError ? e.detail : "error")));
  }, []);

  if (error) return <Alert variant="destructive">{error}</Alert>;
  if (key === null) return <p className="text-sm text-muted-foreground">Loading…</p>;
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p>Algorithm Ed25519</p>
      <p className="font-mono break-all">{key.fingerprint}</p>
      <p className="text-muted-foreground">Made {DATE_FORMAT.format(new Date(key.created_at))}</p>
      <Button variant="outline" className="self-start"
        onClick={() => saveBlob(new Blob([key.public_key_pem], { type: "application/x-pem-file" }), PEM_NAME)}>
        <DownloadIcon />
        Download public key
      </Button>
      <p className="text-muted-foreground">
        To check a package without the app, unpack it and run{" "}
        <code className="font-mono break-all">
          openssl pkeyutl -verify -pubin -inkey {PEM_NAME} -rawin -in manifest.json -sigfile manifest.sig
        </code>
        . Use this key, not the copy inside the package.
      </p>
    </div>
  );
}
