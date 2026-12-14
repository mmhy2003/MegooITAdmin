"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Conversation } from "@/components/assistant/conversation";
import { SessionList } from "@/components/assistant/session-list";
import type { Me } from "@/components/profile/profile-page";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Alert } from "@/components/ui/alert";
import { ApiError, apiFetch } from "@/lib/api";
import { listProfiles } from "@/lib/assistant/api";
import { Chat } from "@/lib/assistant/chat";
import { CHAT_TABS_FULL_TEXT } from "@/lib/assistant/tab";

export const NO_PROFILE_TEXT = "No agent profile yet. The Owner adds one in Settings.";
export const MAY_NOT_START_TEXT = "You may not start agent sessions.";

/** Whether the person may start a chat: "yes", "none" without a profile, "forbidden", or null while reading. */
type Starting = "yes" | "none" | "forbidden" | null;

const noSubscribe = () => () => {};
const noSnapshot = () => null;

/** The id of the person whose session the chat shows, once the socket has shown it. */
function useOwner(chat: Chat | null): string | null {
  const snapshot = useSyncExternalStore(
    chat === null ? noSubscribe : (listener) => chat.subscribe(listener),
    chat === null ? noSnapshot : () => chat.snapshot(),
    chat === null ? noSnapshot : () => chat.snapshot(),
  );
  return snapshot?.session?.user_id ?? null;
}

/**
 * The Assistant page: the person's own agent sessions beside the chat of the one in the address
 * (`/assistant?session=<id>`), or a new chat. Someone else's session, opened by its address, is read-only. `&at=<time>`
 * opens the transcript at that moment.
 */
export function AssistantPage() {
  const router = useRouter();
  const params = useSearchParams();
  const selected = params.get("session");
  const at = params.get("at") ?? undefined;
  const store = useTerminalStore();
  // Each New chat press makes a fresh chat; 0 is none asked.
  const [fresh, setFresh] = useState(0);
  const [chat, setChat] = useState<Chat | null>(null);
  const chatRef = useRef<Chat | null>(null);
  // The New chat press the page has made a chat for: the plain address after it shows no chat.
  const usedFresh = useRef(0);
  const [reload, setReload] = useState(0);
  const [starting, setStarting] = useState<Starting>(null);
  const [meId, setMeId] = useState<string | null>(null);
  const [tabError, setTabError] = useState<string | null>(null);
  const owner = useOwner(chat);

  useEffect(() => {
    let live = true;
    apiFetch<Me>("/auth/me").then(
      (me) => live && setMeId(me.user.id),
      () => {},
    );
    listProfiles().then(
      (profiles) => live && setStarting(profiles.length > 0 ? "yes" : "none"),
      (e: unknown) => live && setStarting(e instanceof ApiError && e.status === 403 ? "forbidden" : "none"),
    );
    return () => {
      live = false;
    };
  }, []);

  // One chat per selection: kept when the address only catches up with a new chat's session, else replaced. The plain
  // address shows a new chat only for a New chat press not yet used, and otherwise none.
  useEffect(() => {
    const current = chatRef.current;
    if (current !== null && selected !== null && current.snapshot().sessionId === selected) return;
    const asked = selected === null && fresh > usedFresh.current;
    if (current === null && selected === null && !asked) return;
    current?.dispose();
    if (asked) usedFresh.current = fresh;
    const next = selected !== null ? new Chat({ sessionId: selected }) : asked ? new Chat() : null;
    chatRef.current = next;
    setChat(next);
  }, [selected, fresh]);

  useEffect(
    () => () => {
      chatRef.current?.dispose();
      chatRef.current = null;
    },
    [],
  );

  // A new chat's first message gives it a session: the address and the list follow.
  useEffect(() => {
    if (chat === null || chat.snapshot().sessionId !== null) return;
    // Once only: the chat changes on every piece of the reply after that.
    const off = chat.subscribe(() => {
      const { sessionId } = chat.snapshot();
      if (sessionId === null) return;
      off();
      if (chatRef.current !== chat) return;
      router.replace(`/assistant?session=${sessionId}`);
      setReload((n) => n + 1);
    });
    return off;
  }, [chat, router]);

  function select(id: string) {
    setTabError(null);
    router.replace(`/assistant?session=${id}`);
  }

  function startNew() {
    setTabError(null);
    setFresh((n) => n + 1);
    if (selected !== null) router.replace("/assistant");
  }

  function openInSessions(sessionId: string) {
    const result = store.openChat({ sessionId });
    if (!result.ok) {
      setTabError(CHAT_TABS_FULL_TEXT);
      return;
    }
    router.push("/sessions");
  }

  const readOnly = owner !== null && meId !== null && owner !== meId;
  return (
    <div className="grid h-[calc(100svh-8rem)] min-h-0 gap-4 md:grid-cols-[18rem_1fr]">
      <SessionList
        selectedId={selected}
        onSelect={select}
        onNewChat={starting === "yes" ? startNew : null}
        reload={reload}
      />
      <section aria-label="Chat" className="flex min-h-0 flex-col rounded-lg border border-line">
        {tabError !== null && (
          <Alert variant="destructive" className="m-3 w-auto">
            {tabError}
          </Alert>
        )}
        {chat !== null ? (
          <Conversation
            chat={chat}
            place="page"
            readOnly={readOnly}
            // A tab is never read-only: someone else's session stays on this page.
            onOpenInSessions={
              readOnly
                ? undefined
                : () => {
                    const { sessionId } = chat.snapshot();
                    if (sessionId !== null) openInSessions(sessionId);
                  }
            }
            onNewChat={starting === "yes" ? startNew : undefined}
            at={at}
          />
        ) : (
          <div className="p-6 text-sm text-muted-foreground">
            {starting === "forbidden"
              ? MAY_NOT_START_TEXT
              : starting === "none"
                ? NO_PROFILE_TEXT
                : "Pick an agent session, or start a new chat."}
          </div>
        )}
      </section>
    </div>
  );
}
