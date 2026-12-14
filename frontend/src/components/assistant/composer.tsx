"use client";

import { Bell, FileText, Server, Square, TerminalSquare, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import { FindingsPanel, type SecretDialogContext } from "@/components/assistant/findings-panel";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { PickableProfile } from "@/lib/assistant/api";
import type { Chat, ChatSnapshot, EvidenceDraft } from "@/lib/assistant/chat";
import { cn } from "@/lib/utils";

type Props = {
  chat: Chat;
  snapshot: ChatSnapshot;
  /** The agent profiles a new chat may start with. */
  profiles: PickableProfile[];
  /** Whether the person may store a finding in the vault. */
  canStore: boolean;
  dialog: SecretDialogContext;
  /** Leave an ended session for a new chat; without it the button is not drawn. */
  onNewChat?: () => void;
};

/** The `Input` look, for the multi-line box the kit has no component for. */
const BOX_CLASSES = cn(
  "w-full min-w-0 resize-y rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs",
  "transition-[color,box-shadow] outline-none placeholder:text-muted-foreground md:text-sm dark:bg-input/30",
  "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
);

const CHIP_CLASSES = "inline-flex items-center gap-1.5 rounded-md border border-line bg-surface-2 px-2 py-1 text-xs";

function linesText(lines: number): string {
  return lines === 1 ? "1 line" : `${lines} lines`;
}

function EvidenceChip({ piece, onRemove }: { piece: EvidenceDraft; onRemove: () => void }) {
  const Icon = piece.kind === "terminal" ? TerminalSquare : piece.kind === "alert" ? Bell : FileText;
  return (
    <li data-testid="evidence-chip" className={CHIP_CLASSES}>
      <Icon className="size-3.5 text-cyan-ink" aria-hidden />
      <span className="font-medium">{piece.label}</span>
      <span className="text-muted-foreground">{piece.serverName}</span>
      {piece.kind !== "alert" && <span className="text-muted-foreground">{linesText(piece.lines)}</span>}
      <button
        type="button"
        aria-label={`Remove ${piece.label}`}
        className="rounded-sm text-muted-foreground hover:text-foreground"
        onClick={onRemove}
      >
        <X className="size-3.5" aria-hidden />
      </button>
    </li>
  );
}

/**
 * Where the person writes to the agent: the profile of a new chat, the About chip, the evidence to send, the
 * findings of a refused message, and Send or, during a turn, Stop.
 */
export function Composer({ chat, snapshot, profiles, canStore, dialog, onNewChat }: Props) {
  const [picked, setProfileId] = useState("");
  // The profiles may arrive after the composer: until the person picks one, the first is chosen.
  const profileId = profiles.some((p) => p.id === picked) ? picked : (profiles[0]?.id ?? "");
  const { draft, session, sessionId, sending, findings } = snapshot;
  const isNew = sessionId === null;
  const turn = session?.turn_in_progress ?? false;
  const profile = isNew && profileId !== "" ? profileId : undefined;

  if (session?.ended_at) {
    return (
      <div className="flex items-center justify-between gap-3 border-t border-line p-3 text-sm">
        <span className="text-muted-foreground">This agent session has ended</span>
        {onNewChat && (
          <Button type="button" size="sm" onClick={onNewChat}>
            New chat
          </Button>
        )}
      </div>
    );
  }

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    void chat.send({ profileId: profile });
  }

  return (
    <div className="space-y-2 border-t border-line p-3">
      {isNew && (
        <div className="flex items-center gap-2">
          <Label htmlFor="composer-profile" className="text-sm">
            Agent profile
          </Label>
          <Select value={profileId} onValueChange={setProfileId}>
            <SelectTrigger id="composer-profile" aria-label="Agent profile" size="sm" className="w-56">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {profiles.map((p) => (
                <SelectItem key={p.id} value={p.id}>
                  {p.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}
      {(draft.about !== null || draft.evidence.length > 0) && (
        <ul className="flex flex-wrap gap-2">
          {draft.about !== null && (
            <li className={CHIP_CLASSES}>
              <Server className="size-3.5 text-cyan-ink" aria-hidden />
              <span>About {draft.about.serverName}</span>
              <button
                type="button"
                aria-label={`Remove About ${draft.about.serverName}`}
                className="rounded-sm text-muted-foreground hover:text-foreground"
                onClick={() => chat.clearAbout()}
              >
                <X className="size-3.5" aria-hidden />
              </button>
            </li>
          )}
          {draft.evidence.map((piece) => (
            <EvidenceChip key={piece.id} piece={piece} onRemove={() => chat.removeEvidence(piece.id)} />
          ))}
        </ul>
      )}
      {findings !== null && findings.findings.length > 0 && (
        <FindingsPanel
          text={findings.text}
          findings={findings.findings}
          canStore={canStore}
          dialog={dialog}
          onStored={(index, name) => chat.storeFinding(index, name)}
          onRemove={(index) => chat.removeFinding(index)}
          onOverride={() => void chat.send({ profileId: profile, allowSecretLike: true })}
        />
      )}
      {/* Only the input is the form: a submit inside the panel's portalled dialog would bubble into it. */}
      <form onSubmit={submit} className="flex items-end gap-2">
        <textarea
          aria-label="Message"
          rows={3}
          className={BOX_CLASSES}
          value={draft.text}
          onChange={(e) => chat.setText(e.target.value)}
        />
        {turn ? (
          <Button type="button" variant="outline" onClick={() => void chat.stop()}>
            <Square aria-hidden />
            Stop
          </Button>
        ) : (
          <Button type="submit" disabled={sending || draft.text.trim() === "" || (isNew && profile === undefined)}>
            Send
          </Button>
        )}
      </form>
    </div>
  );
}
