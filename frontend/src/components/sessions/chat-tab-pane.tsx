"use client";

import { Conversation } from "@/components/assistant/conversation";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import type { ChatTabSnapshot } from "@/lib/assistant/tab";

/** A chat tab's pane: the conversation of the tab's chat, which follows its session whether drawn or not. */
export function ChatTabPane({ snapshot }: { snapshot: ChatTabSnapshot }) {
  const store = useTerminalStore();
  const tab = store.chatTab(snapshot.id);
  if (tab === undefined) return null;
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <Conversation chat={tab.chat} place="tab" readOnly={false} />
    </div>
  );
}
