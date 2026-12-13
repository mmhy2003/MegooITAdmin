"use client";

import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { EvidenceStored } from "@/lib/assistant/api";

/** A piece of evidence under a person's message: its label, server, size and redacted text. */

/** Longer evidence is collapsed to this many lines until the person asks for all of it. */
export const COLLAPSED_LINES = 6;

export function EvidenceBlock({ evidence }: { evidence: EvidenceStored }) {
  const [open, setOpen] = useState(false);
  const lines = evidence.text.split("\n");
  const long = lines.length > COLLAPSED_LINES;
  const shown = long && !open ? lines.slice(0, COLLAPSED_LINES).join("\n") : evidence.text;
  return (
    <div data-testid="evidence-block" className="rounded-md border border-line bg-surface-2">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-2 py-1 text-xs">
        <span className="font-medium">{evidence.label}</span>
        <span className="font-mono text-muted-foreground">{evidence.server}</span>
        <span className="text-muted-foreground">
          {evidence.lines} {evidence.lines === 1 ? "line" : "lines"}
        </span>
        {evidence.redacted > 0 && <Badge variant="outline">{evidence.redacted} redacted</Badge>}
        {evidence.masked > 0 && (
          <Badge variant="outline" className="border-amber text-amber-ink">
            {evidence.masked} masked
          </Badge>
        )}
      </div>
      <pre data-testid="evidence-text" className="overflow-x-auto px-2 py-1 font-mono text-xs whitespace-pre">
        {shown}
      </pre>
      {long && (
        <Button variant="ghost" size="sm" className="h-7 w-full rounded-t-none" onClick={() => setOpen(!open)}>
          {open ? "Show less" : "Show all"}
        </Button>
      )}
    </div>
  );
}
