import { goTo } from "@/lib/auth/navigate";
import { BACKOFF_MS, NOT_SIGNED_IN_CLOSE } from "@/lib/live-socket";

/** The systemd unit or container a process belongs to, read from its cgroup. */
export type ProcessLabel = { kind: "container" | "unit"; name: string };
/** Why no action may touch a process. */
export type Protection = "pid_1" | "kernel" | "sshd" | "platform" | "group";
/** One process of the table; `start` is its start time in clock ticks since boot, `rss` in bytes. */
export type ProcessRow = {
  pid: number;
  start: number;
  started_at: string;
  ppid: number;
  name: string;
  user: string;
  state: string;
  threads: number;
  nice: number;
  /** Null in a process's first sample; 100 is one core. */
  cpu: number | null;
  rss: number;
  kernel: boolean;
  cgroup: string;
  label: ProcessLabel | null;
  cmdline: string;
  protected: Protection | null;
};
export type Port = { address: string; port: number };
export type ServerMessage =
  | {
      type: "watching";
      server_id: string;
      time: string;
      ctl: number | null;
      hidden: boolean;
      require_reason: boolean;
      truncated: boolean;
      memory_total: number;
      processes: ProcessRow[];
    }
  | {
      type: "changes";
      time: string;
      changed: (Partial<ProcessRow> & { pid: number; start: number })[];
      gone: { pid: number; start: number }[];
      truncated: boolean;
    }
  | { type: "details"; pid: number; start: number; ports: Port[] | null; files: number | null; read_at: string }
  | { type: "details_failed"; pid: number; start: number; reason: string }
  | { type: "refused" | "stopped"; reason: string }
  | { type: "error"; detail: string };
export type ProcessSocketStatus = "connecting" | "live" | "reconnecting" | "closed";

/** The shortest time between two `active` frames: the backend's idle rule counts in minutes. */
export const ACTIVE_EVERY_MS = 60_000;

export type ProcessSocketOptions = {
  serverId: string;
  onMessage: (m: ServerMessage) => void;
  onStatus: (s: ProcessSocketStatus) => void;
  now?: () => number;
};

/** The address of the process socket on the page's own host. */
export function processesSocketUrl(location: Pick<Location, "protocol" | "host">): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/api/ws/processes`;
}

/**
 * The process socket of one Processes tab: watches its server after every open, holds the feed while the document is
 * hidden and watches again when it is visible.
 */
export class ProcessSocket {
  readonly #options: ProcessSocketOptions;
  readonly #now: () => number;
  #socket: WebSocket | null = null;
  #timer: ReturnType<typeof setTimeout> | null = null;
  #attempt = 0;
  #lastActive: number | null = null;
  #closed = false;

  constructor(options: ProcessSocketOptions) {
    this.#options = options;
    this.#now = options.now ?? Date.now;
    document.addEventListener("visibilitychange", this.#onVisibility);
    this.#connect();
  }

  /** Ask for the server's whole table again, as after Resume from idle. Nothing while not open. */
  watch(): void {
    this.#send({ type: "watch", server_id: this.#options.serverId });
  }

  /** Stop receiving the table; the socket stays open and a watch resumes it. */
  hold(): void {
    this.#send({ type: "hold" });
  }

  /** Ask for the open ports and open file count of one process. */
  details(pid: number, start: number): void {
    this.#send({ type: "details", pid, start });
  }

  /** Tell the backend someone is watching, at most once per ACTIVE_EVERY_MS and only while open. */
  active(): void {
    if (!this.#isOpen()) return;
    const now = this.#now();
    if (this.#lastActive !== null && now - this.#lastActive < ACTIVE_EVERY_MS) return;
    this.#lastActive = now;
    this.#send({ type: "active" });
  }

  /** Final: the socket closes and never reconnects. */
  close(): void {
    this.#closed = true;
    document.removeEventListener("visibilitychange", this.#onVisibility);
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
    const socket = new WebSocket(processesSocketUrl(window.location));
    this.#socket = socket;
    if (this.#attempt === 0) this.#options.onStatus("connecting");
    socket.onopen = () => {
      this.#attempt = 0;
      this.#options.onStatus("live");
      this.watch();
    };
    socket.onmessage = (event: MessageEvent) => {
      let message: ServerMessage;
      try {
        message = JSON.parse(String(event.data)) as ServerMessage;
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

  #send(frame: Record<string, unknown>): void {
    if (this.#isOpen()) this.#socket?.send(JSON.stringify(frame));
  }

  #clearTimer(): void {
    if (this.#timer !== null) clearTimeout(this.#timer);
    this.#timer = null;
  }

  readonly #onVisibility = () => {
    if (this.#closed) return;
    if (document.visibilityState === "visible") this.watch();
    else this.hold();
  };
}
