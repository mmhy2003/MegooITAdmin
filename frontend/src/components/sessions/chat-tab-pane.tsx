"use client";

import { useState } from "react";
import { Conversation } from "@/components/assistant/conversation";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Alert } from "@/components/ui/alert";
import { CHAT_TABS_FULL_TEXT, type ChatTabSnapshot } from "@/lib/assistant/tab";

/**
 * A chat tab's pane: the conversation of the tab's chat, which follows its session whether drawn or not. New chat of
 * an ended session opens a new chat tab beside it, about the same server.
 */
export function ChatTabPane({ snapshot }: { snapshot: ChatTabSnapshot }) {
  const store = useTerminalStore();
  const [error, setError] = useState<string | null>(null);
  const tab = store.chatTab(snapshot.id);
  if (tab === undefined) return null;

  function newChat() {
    const opened = store.openChat({ about: snapshot.about ?? undefined }, { beside: true });
    setError(opened.ok ? null : CHAT_TABS_FULL_TEXT);
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {error !== null && (
        <Alert variant="destructive" className="m-3 w-auto">
          {error}
        </Alert>
      )}
      <Conversation chat={tab.chat} place="tab" readOnly={false} onNewChat={newChat} />
    </div>
  );
}
