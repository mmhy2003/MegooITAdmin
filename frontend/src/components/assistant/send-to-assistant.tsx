"use client";

import { Bot, ChevronDown } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { type ComponentProps, useState } from "react";
import { useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { MAX_EVIDENCE, type EvidenceDraft } from "@/lib/assistant/chat";
import { CHAT_TABS_FULL_TEXT, type ChatTabSnapshot } from "@/lib/assistant/tab";

type Piece = Omit<EvidenceDraft, "id">;

/** The most one piece of evidence may hold; the API refuses more. */
const MAX_LINES = 200;
const MAX_BYTES = 64 * 1024;
export const EVIDENCE_LIMIT_TEXT = "Select at most 200 lines or 64 KiB";
export const ONE_ALERT_TEXT = "This chat holds an alert already";

const encoder = new TextEncoder();

/** An alert carries no text from the browser: the API writes it, so only text pieces are measured. */
function tooLarge(piece: Piece): boolean {
  if (piece.kind === "alert") return false;
  return piece.lines > MAX_LINES || encoder.encode(piece.text).length > MAX_BYTES;
}

/**
 * "Send to assistant": attaches `pieces` to the draft of a chat tab. With no chat tab open (ended ones aside) it opens
 * one, with one it uses it, with several it asks which. The chat is shown and, outside Sessions, the browser goes
 * there. `pieces` is read when drawn and when sent; `disabledReason` says why there is nothing to send. A chat
 * holds one alert at most.
 */
export function SendToAssistant({ pieces, disabledReason, label = "Send to assistant", size = "sm" }: {
  pieces: () => Piece[];
  disabledReason: string | null;
  label?: string;
  size?: ComponentProps<typeof Button>["size"];
}) {
  const store = useTerminalStore();
  const { sessions } = useTerminals();
  const pathname = usePathname();
  const router = useRouter();
  const [notice, setNotice] = useState<string | null>(null);

  // An ended chat's input is gone, so evidence added to its draft could never be sent.
  const chats = sessions.filter((s): s is ChatTabSnapshot => s.kind === "chat" && s.state !== "ended");
  const overLimit = disabledReason === null && pieces().some(tooLarge);
  const reason = disabledReason ?? (overLimit ? EVIDENCE_LIMIT_TEXT : null);
  const onSessions = pathname === "/sessions";

  function send(tabId: string | null) {
    const list = pieces();
    if (list.length === 0) return;
    if (list.some(tooLarge)) {
      setNotice(EVIDENCE_LIMIT_TEXT);
      return;
    }
    const existing = tabId === null ? undefined : store.chatTab(tabId);
    if (existing !== undefined) {
      const held = existing.chat.snapshot().draft.evidence.length;
      if (held + list.length > MAX_EVIDENCE) {
        setNotice(`This chat holds ${held} ${held === 1 ? "piece" : "pieces"} of evidence already`);
        return;
      }
      const hasAlert = existing.chat.snapshot().draft.evidence.some((piece) => piece.kind === "alert");
      if (hasAlert && list.some((piece) => piece.kind === "alert")) {
        setNotice(ONE_ALERT_TEXT);
        return;
      }
      for (const piece of list) existing.chat.addEvidence(piece);
      if (!store.snapshot().shownIds.includes(existing.id)) store.toggleShown(existing.id);
      store.focus(existing.id);
    } else {
      const opened = store.openChat({}, { beside: onSessions });
      if (!opened.ok) {
        setNotice(CHAT_TABS_FULL_TEXT);
        return;
      }
      const chat = store.chatTab(opened.id)!.chat;
      for (const piece of list) chat.addEvidence(piece);
    }
    setNotice(null);
    if (!onSessions) router.push("/sessions");
  }

  const several = chats.length > 1;
  const button = (
    <Button
      variant="outline"
      size={size}
      disabled={reason !== null}
      title={reason ?? undefined}
      onClick={several ? undefined : () => send(chats[0]?.id ?? null)}
    >
      <Bot aria-hidden />
      {label}
      {several && <ChevronDown aria-hidden />}
    </Button>
  );
  const shown = notice ?? (overLimit ? EVIDENCE_LIMIT_TEXT : null);

  return (
    <div className="flex items-center gap-2">
      {several ? (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>{button}</DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {chats.map((chat) => (
              <DropdownMenuItem key={chat.id} onSelect={() => send(chat.id)}>
                {chat.title}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      ) : (
        button
      )}
      {shown !== null && (
        <p role="status" className="text-xs text-muted-foreground">
          {shown}
        </p>
      )}
    </div>
  );
}
