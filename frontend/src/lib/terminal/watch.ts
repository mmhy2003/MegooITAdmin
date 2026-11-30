import { NOT_SIGNED_IN_CLOSE } from "@/lib/live-socket";
import { endedText } from "@/lib/terminal/protocol";
import type { ViewTerminalFactory, ViewTerminalHandle } from "@/lib/terminal/xterm";

export const WATCH_PATH = "/api/ws/terminal/watch";

export type WatchState = "connecting" | "watching" | "ended" | "refused";
/** `detail` is the refusal or the end reason; `cols` and `rows` are the watched terminal's size. */
export type WatchSnapshot = { state: WatchState; detail: string | null; cols: number | null; rows: number | null };

export type WatchSessionOptions = {
  createTerminal: ViewTerminalFactory;
  onChange: () => void;
  location?: Pick<Location, "protocol" | "host">;
};

/** The watch socket's messages (see `backend/app/remote/watch.py`); a detail or reason is kept as a string. */
type WatchMessage =
  | { type: "watching"; cols: number; rows: number }
  | { type: "resize"; cols: number; rows: number }
  | { type: "ended"; reason: string }
  | { type: "refused"; detail: string }
  | { type: "data"; bytes: Uint8Array };

/** The texts of the refusals and ends of a watch; the session's own end reasons are in `ENDED_TEXTS`. */
export const WATCH_TEXTS: Record<string, string> = {
  forbidden: "Only an Owner can watch a session.",
  not_found: "This session does not exist.",
  not_live: "This session has ended. Its recording is below.",
  too_many_watchers: "Five people are watching this session already.",
  too_slow: "The watch stopped because this browser fell behind.",
  signed_out: "You were signed out.",
  invalid_message: "The watch could not start.",
};

/** The text for a refusal or the reason a watch ended. */
export function watchText(detail: string): string {
  return Object.hasOwn(WATCH_TEXTS, detail) ? WATCH_TEXTS[detail] : endedText(detail);
}

function watchSocketUrl(location: Pick<Location, "protocol" | "host">): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}${WATCH_PATH}`;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A frame of the watch socket as a message: a binary frame is output, a text frame JSON. Anything else is null. */
function parseWatchMessage(data: unknown): WatchMessage | null {
  if (data instanceof ArrayBuffer) return { type: "data", bytes: new Uint8Array(data) };
  if (typeof data !== "string") return null;
  let m: unknown;
  try {
    m = JSON.parse(data);
  } catch {
    return null;
  }
  if (!isObject(m)) return null;
  switch (m.type) {
    case "watching":
    case "resize":
      return typeof m.cols === "number" && typeof m.rows === "number"
        ? { type: m.type, cols: m.cols, rows: m.rows }
        : null;
    case "ended":
      return typeof m.reason === "string" ? { type: "ended", reason: m.reason } : null;
    case "refused":
      return typeof m.detail === "string" ? { type: "refused", detail: m.detail } : null;
    default:
      return null;
  }
}

/**
 * One watched session: its socket and a read-only terminal. The socket opens with `start()` and only ever sends the
 * watch message; the terminal is made on the first `attach()`, and output that comes before is written then. The watch
 * ends with its socket: nothing reconnects it.
 */
export class WatchSession {
  readonly sessionId: string;
  readonly #createTerminal: ViewTerminalFactory;
  readonly #onChange: () => void;
  readonly #location: Pick<Location, "protocol" | "host"> | undefined;
  #socket: WebSocket | null = null;
  #handle: ViewTerminalHandle | null = null;
  #creating = false;
  #host: HTMLDivElement | null = null;
  #pending: Uint8Array[] = [];
  #disposed = false;
  #snapshot: WatchSnapshot = { state: "connecting", detail: null, cols: null, rows: null };

  constructor(sessionId: string, options: WatchSessionOptions) {
    this.sessionId = sessionId;
    this.#createTerminal = options.createTerminal;
    this.#onChange = options.onChange;
    this.#location = options.location;
  }

  /** Open the socket and ask to watch the session. */
  start(): void {
    const socket = new WebSocket(watchSocketUrl(this.#location ?? window.location));
    socket.binaryType = "arraybuffer";
    this.#socket = socket;
    socket.onopen = () => socket.send(JSON.stringify({ type: "watch", session_id: this.sessionId }));
    socket.onmessage = (event) => this.#message(event.data);
    socket.onclose = (event) => this.#closed(event.code);
  }

  /** Show the terminal in `el`. The first call makes and opens it; a later one moves it there. */
  attach(el: HTMLElement): void {
    if (this.#disposed) return;
    if (this.#host === null) {
      this.#host = document.createElement("div");
      this.#host.style.width = "100%";
      this.#host.style.height = "100%";
    }
    el.appendChild(this.#host);
    if (this.#handle === null && !this.#creating) void this.#create();
  }

  /** The same object until something changes. */
  snapshot(): WatchSnapshot {
    return this.#snapshot;
  }

  /** Final: the socket closes, the terminal goes, and onChange is not called any more. */
  dispose(): void {
    if (this.#disposed) return;
    this.#disposed = true;
    this.#socket?.close();
    this.#socket = null;
    this.#handle?.dispose();
    this.#handle = null;
    this.#host?.remove();
    this.#host = null;
    this.#pending = [];
  }

  async #create(): Promise<void> {
    this.#creating = true;
    const handle = await this.#createTerminal();
    this.#creating = false;
    if (this.#disposed || this.#host === null) {
      handle.dispose();
      return;
    }
    this.#handle = handle;
    const { terminal } = handle;
    terminal.open(this.#host);
    const { cols, rows } = this.#snapshot;
    if (cols !== null && rows !== null) terminal.resize(cols, rows);
    for (const bytes of this.#pending) terminal.write(bytes);
    this.#pending = [];
  }

  #message(data: unknown): void {
    if (this.#disposed) return;
    const m = parseWatchMessage(data);
    if (m === null) return;
    switch (m.type) {
      case "watching":
        this.#update({ state: "watching", cols: m.cols, rows: m.rows });
        this.#handle?.terminal.resize(m.cols, m.rows);
        return;
      case "resize":
        this.#update({ cols: m.cols, rows: m.rows });
        this.#handle?.terminal.resize(m.cols, m.rows);
        return;
      case "data":
        if (this.#handle !== null) this.#handle.terminal.write(m.bytes);
        else this.#pending.push(m.bytes);
        return;
      case "ended":
        this.#update({ state: "ended", detail: m.reason });
        return;
      case "refused":
        this.#update({ state: "refused", detail: m.detail });
        return;
    }
  }

  #closed(code: number): void {
    this.#socket = null;
    if (this.#disposed) return;
    const state = this.#snapshot.state;
    if (state === "connecting") {
      this.#update({ state: "refused", detail: code === NOT_SIGNED_IN_CLOSE ? "signed_out" : "unreachable" });
    } else if (state === "watching") {
      this.#update({ state: "ended", detail: code === NOT_SIGNED_IN_CLOSE ? "signed_out" : "disconnected" });
    }
  }

  #update(change: Partial<WatchSnapshot>): void {
    this.#snapshot = { ...this.#snapshot, ...change };
    this.#onChange();
  }
}
