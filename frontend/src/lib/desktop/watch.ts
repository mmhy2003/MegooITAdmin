import { NOT_SIGNED_IN_CLOSE } from "@/lib/live-socket";
import {
  DESKTOP_FAILED_TEXTS,
  DESKTOP_WATCH_PATH,
  desktopEndedText,
  desktopSocketUrl,
  type DesktopProtocol,
} from "@/lib/desktop/protocol";
import { createGuacClient, type GuacClientFactory, type GuacClientLike } from "@/lib/desktop/session";
import { DesktopTunnel } from "@/lib/desktop/tunnel";
import { WATCH_TEXTS } from "@/lib/terminal/watch";

export type DesktopWatchState = "connecting" | "watching" | "ended" | "refused";
/** `detail` is the refusal or the end reason. */
export type DesktopWatchSnapshot = { state: DesktopWatchState; detail: string | null };

export type DesktopWatchSessionOptions = {
  createGuacClient?: GuacClientFactory;
  onChange: () => void;
  location?: Pick<Location, "protocol" | "host">;
};

/** The watch socket's messages (see `backend/app/desktop/watch.py`); a detail or reason is kept as a string. */
type DesktopWatchMessage =
  | { type: "watching"; protocol: DesktopProtocol }
  | { type: "ended"; reason: string }
  | { type: "refused"; detail: string }
  | { type: "instructions"; bytes: Uint8Array };

/** The instructions a watcher sends: the backend passes only these to guacd, and this page sends nothing else. */
const FLOW_CONTROL = new Set(["sync", "ack", "nop"]);

/** The texts of the refusals and ends of a desktop watch; the desktop's own end reasons are in `DESKTOP_ENDED_TEXTS`. */
export const DESKTOP_WATCH_TEXTS: Record<string, string> = {
  ...WATCH_TEXTS,
  not_a_desktop: "This session is a terminal, not a desktop.",
  desktop_error: "The watch could not join the desktop.",
  client_failed: DESKTOP_FAILED_TEXTS.client_failed,
};

/** The text for a refusal or the reason a desktop watch ended. */
export function desktopWatchText(detail: string): string {
  return Object.hasOwn(DESKTOP_WATCH_TEXTS, detail) ? DESKTOP_WATCH_TEXTS[detail] : desktopEndedText(detail);
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A frame of the watch socket as a message: a binary frame is instructions, a text frame JSON. Anything else is null. */
function parseWatchMessage(data: unknown): DesktopWatchMessage | null {
  if (data instanceof ArrayBuffer) return { type: "instructions", bytes: new Uint8Array(data) };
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
      return m.protocol === "rdp" || m.protocol === "vnc" ? { type: "watching", protocol: m.protocol } : null;
    case "ended":
      return typeof m.reason === "string" ? { type: "ended", reason: m.reason } : null;
    case "refused":
      return typeof m.detail === "string" ? { type: "refused", detail: m.detail } : null;
    default:
      return null;
  }
}

/** A tunnel that sends only flow control: what the client would send of the pointer, keys or size goes nowhere. */
class WatchTunnel extends DesktopTunnel {
  sendMessage(...elements: unknown[]): void {
    if (FLOW_CONTROL.has(String(elements[0]))) super.sendMessage(...elements);
  }
}

/**
 * One watched desktop: its socket and a Guacamole client that only draws. The socket opens with `start()` and sends
 * the watch message, then only the client's flow control; no keyboard or pointer is ever attached. The client is made
 * on `watching`, and the instructions that come before it are given to it then. The display keeps its own size and
 * is scaled down to fit. The watch ends with its socket: nothing reconnects it.
 */
export class DesktopWatchSession {
  readonly sessionId: string;
  readonly #createGuacClient: GuacClientFactory;
  readonly #onChange: () => void;
  readonly #location: Pick<Location, "protocol" | "host"> | undefined;
  readonly #tunnel: WatchTunnel;
  #socket: WebSocket | null = null;
  #client: GuacClientLike | null = null;
  #creating = false;
  #host: HTMLDivElement | null = null;
  #pending: Uint8Array[] = [];
  #size = { width: 0, height: 0 };
  #disposed = false;
  #snapshot: DesktopWatchSnapshot = { state: "connecting", detail: null };

  constructor(sessionId: string, options: DesktopWatchSessionOptions) {
    this.sessionId = sessionId;
    this.#createGuacClient = options.createGuacClient ?? createGuacClient;
    this.#onChange = options.onChange;
    this.#location = options.location;
    this.#tunnel = new WatchTunnel((bytes) => {
      if (this.#socket?.readyState === WebSocket.OPEN) this.#socket.send(bytes);
    });
  }

  /** Open the socket and ask to watch the desktop. */
  start(): void {
    const socket = new WebSocket(desktopSocketUrl(this.#location ?? window.location, DESKTOP_WATCH_PATH));
    socket.binaryType = "arraybuffer";
    this.#socket = socket;
    socket.onopen = () => socket.send(JSON.stringify({ type: "watch", session_id: this.sessionId }));
    socket.onmessage = (event) => this.#message(event.data);
    socket.onclose = (event) => this.#closed(event.code);
  }

  /** Show the desktop in `el`; a later call moves it there. */
  attach(el: HTMLElement): void {
    if (this.#disposed) return;
    el.appendChild(this.#ensureHost());
  }

  /** The pane is `width` × `height`: the screen is scaled down to fit it. */
  fit(width: number, height: number): void {
    this.#size = { width, height };
    this.#scale();
  }

  /** The same object until something changes. */
  snapshot(): DesktopWatchSnapshot {
    return this.#snapshot;
  }

  /** Final: the socket and the client close, the display goes, and onChange is not called any more. */
  dispose(): void {
    if (this.#disposed) return;
    this.#disposed = true;
    this.#socket?.close();
    this.#socket = null;
    this.#stop();
    this.#host?.remove();
    this.#host = null;
  }

  #ensureHost(): HTMLDivElement {
    if (this.#host === null) {
      const host = document.createElement("div");
      host.style.width = "100%";
      host.style.height = "100%";
      this.#host = host;
    }
    return this.#host;
  }

  /** Make the client. When it cannot be made (a chunk gone after a redeploy), the watch ends and its socket closes. */
  async #create(): Promise<void> {
    this.#creating = true;
    let client: GuacClientLike;
    try {
      client = await this.#createGuacClient(this.#tunnel);
    } catch {
      this.#creating = false;
      if (this.#disposed) return;
      this.#pending = [];
      if (this.#snapshot.state === "watching") this.#update({ state: "ended", detail: "client_failed" });
      this.#socket?.close();
      return;
    }
    this.#creating = false;
    if (this.#disposed || this.#snapshot.state !== "watching") {
      client.disconnect();
      return;
    }
    this.#client = client;
    client.connect();
    for (const bytes of this.#pending) this.#tunnel.receive(bytes);
    this.#pending = [];
    const display = client.getDisplay();
    this.#ensureHost().appendChild(display.getElement());
    display.onresize = () => this.#scale();
    this.#scale();
  }

  #message(data: unknown): void {
    if (this.#disposed) return;
    const m = parseWatchMessage(data);
    if (m === null) return;
    switch (m.type) {
      case "watching":
        this.#update({ state: "watching" });
        if (this.#client === null && !this.#creating) void this.#create();
        return;
      case "instructions":
        if (this.#client !== null) this.#tunnel.receive(m.bytes);
        else if (this.#snapshot.state === "watching") this.#pending.push(m.bytes);
        return;
      case "ended":
        this.#stop();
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
    this.#stop();
    const state = this.#snapshot.state;
    if (state === "connecting") {
      this.#update({ state: "refused", detail: code === NOT_SIGNED_IN_CLOSE ? "signed_out" : "unreachable" });
    } else if (state === "watching") {
      this.#update({ state: "ended", detail: code === NOT_SIGNED_IN_CLOSE ? "signed_out" : "disconnected" });
    }
  }

  /** The watch is over: the client closes. Its display keeps the last screen. */
  #stop(): void {
    this.#tunnel.disconnect();
    this.#client?.disconnect();
    this.#client = null;
    this.#pending = [];
  }

  /** Scale the screen to the pane, never above its own size. */
  #scale(): void {
    const display = this.#client?.getDisplay();
    if (display === undefined) return;
    const width = display.getWidth();
    const height = display.getHeight();
    if (width <= 0 || height <= 0 || this.#size.width <= 0 || this.#size.height <= 0) return;
    display.scale(Math.min(this.#size.width / width, this.#size.height / height, 1));
  }

  #update(change: Partial<DesktopWatchSnapshot>): void {
    this.#snapshot = { ...this.#snapshot, ...change };
    this.#onChange();
  }
}
