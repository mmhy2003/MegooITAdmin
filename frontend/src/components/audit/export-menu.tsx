"use client";

import { DownloadIcon } from "lucide-react";
import { useState } from "react";
import { SigningKeyDialog } from "@/components/audit/signing-key-dialog";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

/**
 * Exporting the events a search finds, verifying a package, and the key that signs them. `query` is the search's,
 * asked for when an export starts, so "Today" ends at that moment.
 */
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- the Export dialog, still to come, takes the query.
export function ExportMenu({ query }: { query: () => URLSearchParams }) {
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
          <DropdownMenuItem disabled>Export these events…</DropdownMenuItem>
          <DropdownMenuItem disabled>Verify an export…</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setKeyOpen(true)}>Signing key…</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <SigningKeyDialog open={keyOpen} onOpenChange={setKeyOpen} />
    </>
  );
}
