import { Chat, type ChatDraft, type ChatOptions, type ChatSnapshot } from "@/lib/assistant/chat";

export type ChatTabState = "new" | "working" | "waiting_approval" | "idle" | "ended";
export type ChatTabSnapshot = {
  kind: "chat";
  id: string;
  sessionId: string | null;
  title: string;
  state: ChatTabState;
  /** The server the chat was opened on, kept after its first message. */
  about: ChatDraft["about"];
};

export const CHAT_TABS_FULL_TEXT = "Five chat tabs are open already. Close one first.";

export type ChatTabTarget = { sessionId?: string; about?: ChatDraft["about"] };

function stateOf(chat: ChatSnapshot): ChatTabState {
  const { sessionId, session, proposals } = chat;
  if (sessionId === null) return "new";
  if (session?.ended_at) return "ended";
  if (session?.turn_in_progress) return "working";
  if (Object.values(proposals).some((p) => p.state === "waiting")) return "waiting_approval";
  return "idle";
}

/**
 * A chat as a workspace tab: it follows its agent session from the moment the tab is made until it is disposed, drawn
 * or not. `onChange` is called only when the tab's face (session, title, state) changes, never per piece of reply.
 */
export class ChatTab {
  readonly id: string;
  readonly chat: Chat;
  readonly #about: ChatDraft["about"];
  readonly #onChange: () => void;
  readonly #unsubscribe: () => void;
  #snapshot: ChatTabSnapshot;

  constructor(
    id: string,
    target: ChatTabTarget,
    options: { onChange: () => void } & Pick<ChatOptions, "location" | "socket">,
  ) {
    this.id = id;
    this.#about = target.about ?? null;
    this.#onChange = options.onChange;
    this.chat = new Chat({
      sessionId: target.sessionId ?? null,
      about: this.#about,
      location: options.location,
      socket: options.socket,
    });
    this.#snapshot = this.#make();
    this.#unsubscribe = this.chat.subscribe(() => {
      const next = this.#make();
      const now = this.#snapshot;
      if (next.sessionId === now.sessionId && next.title === now.title && next.state === now.state) return;
      this.#snapshot = next;
      this.#onChange();
    });
  }

  /** The same object until the session, the title or the state changes. */
  snapshot(): ChatTabSnapshot {
    return this.#snapshot;
  }

  dispose(): void {
    this.#unsubscribe();
    this.chat.dispose();
  }

  #make(): ChatTabSnapshot {
    const chat = this.chat.snapshot();
    const title = chat.session?.title ?? (this.#about ? `About ${this.#about.serverName}` : "New chat");
    return { kind: "chat", id: this.id, sessionId: chat.sessionId, title, state: stateOf(chat), about: this.#about };
  }
}
