import { goTo } from "@/lib/auth/navigate";
import { BACKOFF_MS, NOT_SIGNED_IN_CLOSE } from "@/lib/live-socket";

/** What `WS /api/ws/approvals` sends: the person's sidebar number and a stamp that differs when their inbox does. */
export type InboxMessage = { type: "inbox"; count: number; stamp: string };
export type InboxStatus = "connecting" | "live" | "reconnecting" | "paused";

export type InboxSocketOptions = {
  onMessage: (m: InboxMessage) => void;
  onStatus?: (s: InboxStatus) => void;
};

/** The address of the inbox socket on the page's own host. */
export function inboxSocketUrl(location: Pick<Location, "protocol" | "host">): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/api/ws/approvals`;
}

/** The inbox socket of the shell: reconnects after a drop and rests while the tab is hidden. */
export class InboxSocket {
  readonly #options: InboxSocketOptions;
  #socket: WebSocket | null = null;
  #timer: ReturnType<typeof setTimeout> | null = null;
  #attempt = 0;
  #closed = false;

  constructor(options: InboxSocketOptions) {
    this.#options = options;
    document.addEventListener("visibilitychange", this.#onVisibility);
    if (document.visibilityState === "visible") this.#connect();
    else this.#status("paused");
  }

  /** Final: the socket closes and never reconnects. */
  close(): void {
    this.#closed = true;
    document.removeEventListener("visibilitychange", this.#onVisibility);
    this.#stop();
  }

  #status(s: InboxStatus): void {
    this.#options.onStatus?.(s);
  }

  #connect(): void {
    this.#clearTimer();
    const socket = new WebSocket(inboxSocketUrl(window.location));
    this.#socket = socket;
    if (this.#attempt === 0) this.#status("connecting");
    socket.onopen = () => {
      this.#attempt = 0;
      this.#status("live");
    };
    socket.onmessage = (event: MessageEvent) => {
      let message: InboxMessage;
      try {
        message = JSON.parse(String(event.data)) as InboxMessage;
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
        this.#status("paused");
        goTo("/login?next=" + encodeURIComponent(window.location.pathname + window.location.search));
        return;
      }
      this.#status("reconnecting");
      const wait = BACKOFF_MS[Math.min(this.#attempt, BACKOFF_MS.length - 1)];
      this.#attempt += 1;
      this.#timer = setTimeout(() => this.#connect(), wait);
    };
  }

  /** Close the socket on purpose and cancel any reconnect. */
  #stop(): void {
    this.#clearTimer();
    const socket = this.#socket;
    this.#socket = null;
    socket?.close();
  }

  #clearTimer(): void {
    if (this.#timer !== null) clearTimeout(this.#timer);
    this.#timer = null;
  }

  readonly #onVisibility = () => {
    if (this.#closed) return;
    if (document.visibilityState === "visible") {
      if (this.#socket === null && this.#timer === null) {
        this.#attempt = 0;
        this.#connect();
      }
      return;
    }
    this.#stop();
    this.#status("paused");
  };
}
