"use client";

import { DownloadIcon } from "lucide-react";
import { useState } from "react";
import { ExportDialog } from "@/components/audit/export-dialog";
import { SigningKeyDialog } from "@/components/audit/signing-key-dialog";
import { VerifyExportDialog } from "@/components/audit/verify-export-dialog";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

/**
 * Exporting the events a search finds, verifying a package, and the key that signs them. `query` is the search's,
 * asked for when an export starts, so "Today" ends at that moment.
 */
export function ExportMenu({ query }: { query: () => URLSearchParams }) {
  const [exportOpen, setExportOpen] = useState(false);
  const [verifyOpen, setVerifyOpen] = useState(false);
  const [keyOpen, setKeyOpen] = useState(false);

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="outline">
            <DownloadIcon />
            Export
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => setExportOpen(true)}>Export these events…</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setVerifyOpen(true)}>Verify an export…</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setKeyOpen(true)}>Signing key…</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <ExportDialog open={exportOpen} onOpenChange={setExportOpen} query={query} />
      <VerifyExportDialog open={verifyOpen} onOpenChange={setVerifyOpen} />
      <SigningKeyDialog open={keyOpen} onOpenChange={setKeyOpen} />
    </>
  );
}
