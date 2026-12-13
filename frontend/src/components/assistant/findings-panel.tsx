"use client";

import { ShieldAlert } from "lucide-react";
import { useState } from "react";
import { SecretDialog } from "@/components/secrets/secret-dialog";
import { Button } from "@/components/ui/button";
import type { Finding } from "@/lib/assistant/api";
import { FINDING_LABELS, guessType, maskedPreview, valueOf } from "@/lib/assistant/findings";
import type { Server } from "@/lib/servers";

/** What the New secret dialog needs from its caller: the groups and servers the person may store secrets for. */
export type SecretDialogContext = {
  groups: { id: string; name: string }[];
  platform: boolean;
  servers: Server[];
  /** The dialog opens: the caller may read the servers now. */
  onOpen?: () => void;
};

type Props = {
  /** The exact text the secret scan refused, which the findings point into. */
  text: string;
  findings: Finding[];
  /** Whether the person may create secrets. */
  canStore: boolean;
  dialog: SecretDialogContext;
  /** Finding `index` was stored in the vault as `name`. */
  onStored: (index: number, name: string) => void;
  onRemove: (index: number) => void;
  /** Send the message as it is: the person says these are not secrets. */
  onOverride: () => void;
};

/**
 * The secret-like text of a refused message. Each finding is stored in the vault or removed; the value itself is
 * shown only inside the New secret dialog, which is mounted only while it is open.
 */
export function FindingsPanel({ text, findings, canStore, dialog, onStored, onRemove, onOverride }: Props) {
  const [storing, setStoring] = useState<number | null>(null);
  const finding = storing === null ? null : findings[storing];

  return (
    <div role="region" aria-label="Secret-like text" className="space-y-3 rounded-md border border-amber p-3">
      <p className="flex items-center gap-2 text-sm font-medium">
        <ShieldAlert className="size-4 text-amber-ink" aria-hidden />
        This message looks like it holds secrets. Nothing was sent.
      </p>
      <ul className="space-y-2">
        {findings.map((f, index) => (
          <li key={`${f.start}-${f.end}`} className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-medium">{FINDING_LABELS[f.kind]}</span>
            <code className="font-mono text-muted-foreground">{maskedPreview(text, f)}</code>
            <span className="ml-auto flex items-center gap-2">
              {canStore ? (
                <Button
                  type="button"
                  size="sm"
                  onClick={() => {
                    dialog.onOpen?.();
                    setStoring(index);
                  }}
                >
                  Store in vault
                </Button>
              ) : (
                <span className="text-muted-foreground">Ask an admin to store it</span>
              )}
              <Button type="button" size="sm" variant="outline" onClick={() => onRemove(index)}>
                Remove
              </Button>
            </span>
          </li>
        ))}
      </ul>
      <Button type="button" size="sm" variant="ghost" onClick={onOverride}>
        Send anyway, these are not secrets
      </Button>
      {storing !== null && finding && (
        <SecretDialog
          secret={null}
          open
          onOpenChange={(open) => {
            if (!open) setStoring(null);
          }}
          groups={dialog.groups}
          platform={dialog.platform}
          servers={dialog.servers}
          initial={{ value: valueOf(text, finding), type: guessType(finding.kind) }}
          onCreated={(secret) => onStored(storing, secret.name)}
          onSaved={() => setStoring(null)}
          onGone={() => setStoring(null)}
        />
      )}
    </div>
  );
}
