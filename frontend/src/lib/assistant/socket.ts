import type { Proposal, ProposalSummary, SessionHeader, TranscriptRow, WriteUp } from "@/lib/assistant/api";
import { goTo } from "@/lib/auth/navigate";
import { BACKOFF_MS, NOT_SIGNED_IN_CLOSE } from "@/lib/live-socket";

/** What `WS /api/ws/agent-session` sends: the session once per watch, then its changes and the partial reply. */
export type SessionMessage =
  | { type: "session"; session: SessionHeader; rows: TranscriptRow[]; proposals: ProposalSummary[]; open: Proposal[] }
  | {
      type: "rows";
      rows: TranscriptRow[];
      turn_in_progress: boolean;
      totals: { input_tokens: number; output_tokens: number; cost_microusd: number | null };
      ended_at: string | null;
      write_ups: WriteUp[];
    }
  | { type: "proposal"; proposal: Proposal }
  | { type: "text"; text: string }
  | { type: "refused"; reason: string }
  | { type: "error"; detail: string };
export type AgentSocketStatus = "connecting" | "live" | "reconnecting" | "closed";

export type AgentSocketOptions = {
  onMessage: (m: SessionMessage) => void;
  onStatus: (s: AgentSocketStatus) => void;
  location?: Pick<Location, "protocol" | "host">;
};

/** The address of the session socket on the page's own host. */
export function agentSocketUrl(location: Pick<Location, "protocol" | "host">): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/api/ws/agent-session`;
}

/** The session socket of one chat: watches its session again after every reconnect, from the last row it has. */
export class AgentSessionSocket {
  readonly #options: AgentSocketOptions;
  #socket: WebSocket | null = null;
  #timer: ReturnType<typeof setTimeout> | null = null;
  #attempt = 0;
  #sessionId: string | null = null;
  #after = 0;
  #closed = false;

  constructor(options: AgentSocketOptions) {
    this.#options = options;
  }

  /** Watch a session from row `after`: connects on the first call and sends at once when open. */
  watch(sessionId: string, after: number): void {
    if (this.#closed) return;
    this.#sessionId = sessionId;
    this.#after = after;
    if (this.#isOpen()) this.#send();
    else if (this.#socket === null && this.#timer === null) this.#connect();
  }

  /** The last row the chat has: a reconnect watches from there. */
  setAfter(after: number): void {
    this.#after = after;
  }

  /** Final: the socket closes and never reconnects. */
  close(): void {
    this.#closed = true;
    this.#clearTimer();
    const socket = this.#socket;
    this.#socket = null;
    socket?.close();
  }

  #isOpen(): boolean {
    return this.#socket?.readyState === WebSocket.OPEN;
  }

  #connect(): void {
    this.#clearTimer();
    const socket = new WebSocket(agentSocketUrl(this.#options.location ?? window.location));
    this.#socket = socket;
    if (this.#attempt === 0) this.#options.onStatus("connecting");
    socket.onopen = () => {
      this.#attempt = 0;
      this.#options.onStatus("live");
      this.#send();
    };
    socket.onmessage = (event: MessageEvent) => {
      let message: SessionMessage;
      try {
        message = JSON.parse(String(event.data)) as SessionMessage;
      } catch {
        return;
      }
      this.#options.onMessage(message);
    };
    socket.onclose = (event: CloseEvent) => {
      if (this.#socket !== socket) return;
      this.#socket = null;
      if (event.code === NOT_SIGNED_IN_CLOSE) {
        this.close();
        this.#options.onStatus("closed");
        goTo("/login?next=" + encodeURIComponent(window.location.pathname + window.location.search));
        return;
      }
      this.#options.onStatus("reconnecting");
      const wait = BACKOFF_MS[Math.min(this.#attempt, BACKOFF_MS.length - 1)];
      this.#attempt += 1;
      this.#timer = setTimeout(() => this.#connect(), wait);
    };
  }

  #send(): void {
    if (this.#sessionId === null) return;
    this.#socket?.send(JSON.stringify({ type: "watch", session_id: this.#sessionId, after: this.#after }));
  }

  #clearTimer(): void {
    if (this.#timer !== null) clearTimeout(this.#timer);
    this.#timer = null;
  }
}
