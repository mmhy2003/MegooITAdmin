import type { Client, Display, Keyboard } from "guacamole-common-js";
import { NOT_SIGNED_IN_CLOSE } from "@/lib/live-socket";
import { uploadToDrive } from "@/lib/desktop/drive";
import { loadGuacamole, type GuacamoleModule } from "@/lib/desktop/guacamole";
import {
  desktopSocketUrl,
  parseDesktopMessage,
  type DesktopOpenMessage,
  type DesktopProtocol,
} from "@/lib/desktop/protocol";
import { asTunnel, DesktopTunnel } from "@/lib/desktop/tunnel";
import type { StartResult, TerminalState } from "@/lib/terminal/session";
import { Transfers } from "@/lib/terminal/transfers";

export type DesktopInfo = {
  serverId: string;
  serverName: string;
  protocol: DesktopProtocol;
  accountId: string;
  accountLabel: string;
  reason: string | null;
};

/** The size of the browser's screen for the desktop, in CSS pixels, and its DPI. */
export type DesktopSize = { width: number; height: number; dpi: number };

/**
 * One desktop as the page reads it. `detail` is the refusal, the failure or the end reason; times are epoch ms.
 * `clipboard` and `drive` are what its group allowed when it opened; `remoteClipboard` is the text the remote desktop
 * last copied.
 */
export type DesktopSnapshot = {
  kind: "desktop";
  id: string;
  info: DesktopInfo;
  state: TerminalState;
  detail: string | null;
  sessionId: string | null;
  idleSeconds: number | null;
  lastInputAt: number | null;
  openedAt: number | null;
  durationSeconds: number | null;
  watchers: number;
  endNote: string | null;
  clipboard: boolean;
  drive: boolean;
  remoteClipboard: string | null;
};

/** What a session uses of a Guacamole display. */
export type DisplayLike = Pick<Display, "getElement" | "scale" | "getWidth" | "getHeight" | "onresize">;

/** What a session uses of a `Guacamole.Client`. */
export type GuacClientLike = Pick<
  Client,
  "connect" | "disconnect" | "sendMouseState" | "sendKeyEvent" | "sendSize" | "createClipboardStream" | "onclipboard"
> & { getDisplay(): DisplayLike };

/** Makes the Guacamole client of a desktop, driving the given tunnel. */
export type GuacClientFactory = (tunnel: DesktopTunnel) => Promise<GuacClientLike>;

export type DesktopSessionOptions = {
  createGuacClient?: GuacClientFactory;
  onChange: () => void;
  location?: Pick<Location, "protocol" | "host">;
  now?: () => number;
};

/** The real client, made once the library is loaded. */
export const createGuacClient: GuacClientFactory = async (tunnel) => {
  const Guacamole = await loadGuacamole();
  return new Guacamole.Client(asTunnel(tunnel));
};

/** How long the pane's size must hold before an RDP desktop is resized to it. */
const RESIZE_DEBOUNCE_MS = 250;
/** Pointer and keys move `lastInputAt` at most this often, so a moving pointer does not redraw the page each frame. */
const INPUT_CLOCK_MS = 1000;
/** Control_L, Alt_L and Delete. */
const CTRL_ALT_DEL = [0xffe3, 0xffe9, 0xffff];
/** v and V: with Ctrl or Cmd, a paste. */
const PASTE_KEYS = new Set([0x76, 0x56]);

/**
 * One desktop: its socket (see `backend/app/desktop/socket.py`), the Guacamole client driving a tunnel over it, the
 * pointer and keyboard, and its state. The socket opens with `start()`; the client is made on `opened`, and the
 * instructions that come before it are given to it then. Pointer and keys reach the desktop only while it is attached,
 * keys only while it has the focus. The session ends with its socket: nothing reconnects it.
 */
export class DesktopSession {
  readonly id: string;
  readonly info: DesktopInfo;
  /** The uploads to the shared drive, kept here so they go on while the person moves between pages. */
  readonly transfers: Transfers;
  readonly #createGuacClient: GuacClientFactory;
  readonly #onChange: () => void;
  readonly #location: Pick<Location, "protocol" | "host"> | undefined;
  readonly #now: () => number;
  readonly #tunnel: DesktopTunnel;
  #socket: WebSocket | null = null;
  #resolveStart: ((result: StartResult) => void) | null = null;
  #guacamole: GuacamoleModule | null = null;
  #client: GuacClientLike | null = null;
  #keyboard: Keyboard | null = null;
  #creating = false;
  #host: HTMLDivElement | null = null;
  #pending: Uint8Array[] = [];
  #size: DesktopSize = { width: 0, height: 0, dpi: 96 };
  /** The size the remote desktop has, for RDP. */
  #sentSize: { width: number; height: number } | null = null;
  #resizeTimer: ReturnType<typeof setTimeout> | null = null;
  /** The V of a Ctrl+V left to the browser's paste, while it is held, and whether the desktop has had it. */
  #pasteKey: number | null = null;
  #pasteSent = false;
  #disposed = false;
  #snapshot: DesktopSnapshot;

  constructor(id: string, info: DesktopInfo, options: DesktopSessionOptions) {
    this.id = id;
    this.info = info;
    this.#createGuacClient = options.createGuacClient ?? createGuacClient;
    this.#onChange = options.onChange;
    this.#location = options.location;
    this.#now = options.now ?? Date.now;
    this.transfers = new Transfers(() => this.#snapshot.sessionId, () => this.touch(), uploadToDrive);
    this.#tunnel = new DesktopTunnel((bytes) => {
      if (this.#socket?.readyState === WebSocket.OPEN) this.#socket.send(bytes);
    });
    this.#snapshot = {
      kind: "desktop",
      id,
      info,
      state: "connecting",
      detail: null,
      sessionId: null,
      idleSeconds: null,
      lastInputAt: null,
      openedAt: null,
      durationSeconds: null,
      watchers: 0,
      endNote: null,
      clipboard: false,
      drive: false,
      remoteClipboard: null,
    };
  }

  /** Open the socket and ask for the desktop at `size`. Resolves on `accepted`, `refused` or `failed`, or a close. */
  start(size: DesktopSize): Promise<StartResult> {
    this.#size = size;
    this.#sentSize = { width: size.width, height: size.height };
    const promise = new Promise<StartResult>((resolve) => {
      this.#resolveStart = resolve;
    });
    const socket = new WebSocket(desktopSocketUrl(this.#location ?? window.location));
    socket.binaryType = "arraybuffer";
    this.#socket = socket;
    socket.onopen = () => {
      const open: DesktopOpenMessage = {
        type: "open",
        server_id: this.info.serverId,
        account_id: this.info.accountId,
        reason: this.info.reason,
        width: size.width,
        height: size.height,
        dpi: size.dpi,
      };
      socket.send(JSON.stringify(open));
    };
    socket.onmessage = (event) => this.#message(event.data);
    socket.onclose = (event) => this.#closed(event.code);
    return promise;
  }

  /** The last size the desktop was asked for or fitted to: a reconnect opens at it. */
  size(): DesktopSize {
    return this.#size;
  }

  /** Show the desktop in `el`; a later call moves it there. */
  attach(el: HTMLElement): void {
    if (this.#disposed) return;
    el.appendChild(this.#ensureHost());
  }

  /** Take the desktop out of the page; keys still held are released first. */
  detach(): void {
    this.#keyboard?.reset();
    this.#host?.remove();
  }

  /**
   * The pane is `width` × `height`. An RDP desktop takes that size once it stops changing; a VNC screen keeps its own
   * size and is scaled down to fit.
   */
  fit(width: number, height: number): void {
    this.#size = { ...this.#size, width, height };
    if (this.info.protocol === "vnc") this.#scale();
    else this.#scheduleResize();
  }

  focus(): void {
    this.#host?.focus();
  }

  /** Ctrl+Alt+Del, which the browser's own keyboard cannot send. */
  sendCtrlAltDel(): void {
    const client = this.#client;
    if (client === null || this.#snapshot.state !== "connected") return;
    for (const keysym of CTRL_ALT_DEL) client.sendKeyEvent(1, keysym);
    for (const keysym of [...CTRL_ALT_DEL].reverse()) client.sendKeyEvent(0, keysym);
    this.#input();
  }

  /**
   * Put `text` on the remote desktop's clipboard, when the group allows the clipboard. When it is the paste of a
   * Ctrl+V, the V follows, so the desktop pastes this text rather than what its clipboard held.
   */
  sendClipboard(text: string): void {
    const client = this.#client;
    const Guacamole = this.#guacamole;
    if (client === null || Guacamole === null || this.#snapshot.state !== "connected") return;
    if (!this.#snapshot.clipboard) return;
    const writer = new Guacamole.StringWriter(client.createClipboardStream("text/plain"));
    writer.sendText(text);
    writer.sendEnd();
    this.#sendPasteKey();
  }

  /** Close the socket: the backend ends the desktop. */
  disconnect(): void {
    this.#socket?.close();
  }

  /** Something of this desktop outside the socket moved the backend's idle clock. */
  touch(): void {
    if (this.#snapshot.state === "connected") this.#update({ lastInputAt: this.#now() });
  }

  /** The same object until something changes. */
  snapshot(): DesktopSnapshot {
    return this.#snapshot;
  }

  /** Final: the socket and the client close, the display goes, and onChange is not called any more. */
  dispose(): void {
    if (this.#disposed) return;
    this.detach();
    this.#disposed = true;
    this.#socket?.close();
    this.#socket = null;
    this.#finishStart({ ok: false, detail: "disconnected" });
    this.#stop();
    this.#host = null;
  }

  #ensureHost(): HTMLDivElement {
    if (this.#host === null) {
      const host = document.createElement("div");
      host.tabIndex = 0;
      host.style.width = "100%";
      host.style.height = "100%";
      host.style.outline = "none";
      this.#host = host;
    }
    return this.#host;
  }

  #attached(): boolean {
    return this.#host?.parentElement != null;
  }

  /**
   * Make the client. When the library or the client cannot be made (a chunk gone after a redeploy), the desktop fails
   * and its socket closes, so the backend ends the session.
   */
  async #create(): Promise<void> {
    this.#creating = true;
    let Guacamole: GuacamoleModule;
    let client: GuacClientLike;
    try {
      [Guacamole, client] = await Promise.all([loadGuacamole(), this.#createGuacClient(this.#tunnel)]);
    } catch {
      this.#creating = false;
      if (this.#disposed) return;
      this.#pending = [];
      if (this.#snapshot.state === "connected") this.#update({ state: "failed", detail: "client_failed" });
      this.#socket?.close();
      return;
    }
    this.#creating = false;
    if (this.#disposed || this.#snapshot.state !== "connected") {
      client.disconnect();
      return;
    }
    this.#guacamole = Guacamole;
    this.#client = client;
    client.onclipboard = (stream, mimetype) => {
      if (mimetype !== "text/plain") return;
      const reader = new Guacamole.StringReader(stream);
      let text = "";
      reader.ontext = (part) => {
        text += part;
      };
      reader.onend = () => {
        if (!this.#disposed) this.#update({ remoteClipboard: text });
      };
    };
    client.connect();
    for (const bytes of this.#pending) this.#tunnel.receive(bytes);
    this.#pending = [];

    const display = client.getDisplay();
    const element = display.getElement();
    this.#ensureHost().appendChild(element);
    display.onresize = () => {
      if (this.info.protocol === "vnc") this.#scale();
    };
    const mouse = new Guacamole.Mouse(element);
    mouse.onEach(["mousedown", "mousemove", "mouseup"], (event) => {
      if (this.#client === null || !this.#attached()) return;
      this.#client.sendMouseState((event as unknown as { state: Parameters<Client["sendMouseState"]>[0] }).state, true);
      this.#input();
    });
    const keyboard = new Guacamole.Keyboard(this.#ensureHost());
    keyboard.onkeydown = (keysym) => {
      if (this.#client === null || !this.#attached()) return true;
      if (this.#snapshot.clipboard && PASTE_KEYS.has(keysym) && (keyboard.modifiers.ctrl || keyboard.modifiers.meta)) {
        // The browser pastes only if the key goes through; the V is sent once the pasted text is (or on release).
        this.#pasteKey = keysym;
        this.#pasteSent = false;
        this.#input();
        return true;
      }
      this.#client.sendKeyEvent(1, keysym);
      this.#input();
      return false;
    };
    keyboard.onkeyup = (keysym) => {
      if (this.#client === null || !this.#attached()) return;
      if (keysym === this.#pasteKey) {
        // When nothing was pasted (no text), the desktop pastes its own clipboard, as it would have.
        this.#sendPasteKey();
        this.#pasteKey = null;
        return;
      }
      this.#client.sendKeyEvent(0, keysym);
      this.#input();
    };
    this.#keyboard = keyboard;
    if (this.info.protocol === "vnc") this.#scale();
    else this.#scheduleResize();
  }

  #message(data: unknown): void {
    if (this.#disposed) return;
    const m = parseDesktopMessage(data);
    if (m === null) return;
    switch (m.type) {
      case "instructions":
        if (this.#client !== null) this.#tunnel.receive(m.bytes);
        else this.#pending.push(m.bytes);
        return;
      case "accepted":
        this.#finishStart({ ok: true });
        return;
      case "refused":
      case "failed":
        this.#update({ state: m.type, detail: m.detail });
        this.#finishStart({ ok: false, detail: m.detail });
        this.#socket?.close();
        return;
      case "opened": {
        const now = this.#now();
        this.#update({
          state: "connected",
          sessionId: m.session_id,
          idleSeconds: m.idle_seconds,
          clipboard: m.clipboard,
          drive: m.drive,
          openedAt: now,
          lastInputAt: now,
        });
        if (this.#client === null && !this.#creating) void this.#create();
        return;
      }
      case "active":
        this.#update({ lastInputAt: this.#now() });
        return;
      case "watchers":
        this.#update({ watchers: m.count });
        return;
      case "ended":
        this.#stop();
        this.#update({ state: "ended", detail: m.reason, durationSeconds: m.duration_seconds, endNote: m.note });
        return;
    }
  }

  #closed(code: number): void {
    this.#socket = null;
    if (this.#disposed) return;
    this.#stop();
    const state = this.#snapshot.state;
    if (state === "connecting") {
      const detail = code === NOT_SIGNED_IN_CLOSE ? "signed_out" : "unreachable";
      this.#update({ state: "failed", detail });
      this.#finishStart({ ok: false, detail });
    } else if (state === "connected") {
      this.#update({ state: "ended", detail: code === NOT_SIGNED_IN_CLOSE ? "signed_out" : "disconnected" });
    }
  }

  /**
   * The desktop is over: keys still held are released, then pointer and keys stop and the client closes. Its display
   * keeps the last screen.
   */
  #stop(): void {
    if (this.#resizeTimer !== null) clearTimeout(this.#resizeTimer);
    this.#resizeTimer = null;
    const keyboard = this.#keyboard;
    if (keyboard !== null) {
      keyboard.reset();
      keyboard.onkeydown = null;
      keyboard.onkeyup = null;
    }
    this.#keyboard = null;
    this.#pasteKey = null;
    this.#tunnel.disconnect();
    this.#client?.disconnect();
    this.#client = null;
    this.#pending = [];
  }

  /** Press and release the held V of a Ctrl+V, once. */
  #sendPasteKey(): void {
    const keysym = this.#pasteKey;
    if (keysym === null || this.#pasteSent || this.#client === null) return;
    this.#pasteSent = true;
    this.#client.sendKeyEvent(1, keysym);
    this.#client.sendKeyEvent(0, keysym);
  }

  /** The person used the pointer or the keyboard. */
  #input(): void {
    const last = this.#snapshot.lastInputAt;
    const now = this.#now();
    if (last === null || now - last >= INPUT_CLOCK_MS) this.#update({ lastInputAt: now });
  }

  /** Scale the VNC screen to the pane, never above its own size. */
  #scale(): void {
    const display = this.#client?.getDisplay();
    if (display === undefined) return;
    const width = display.getWidth();
    const height = display.getHeight();
    if (width <= 0 || height <= 0 || this.#size.width <= 0 || this.#size.height <= 0) return;
    display.scale(Math.min(this.#size.width / width, this.#size.height / height, 1));
  }

  #scheduleResize(): void {
    if (this.#resizeTimer !== null) clearTimeout(this.#resizeTimer);
    this.#resizeTimer = setTimeout(() => {
      this.#resizeTimer = null;
      const { width, height } = this.#size;
      const client = this.#client;
      if (client === null || this.#snapshot.state !== "connected" || width <= 0 || height <= 0) return;
      if (this.#sentSize?.width === width && this.#sentSize.height === height) return;
      this.#sentSize = { width, height };
      client.sendSize(width, height);
    }, RESIZE_DEBOUNCE_MS);
  }

  #finishStart(result: StartResult): void {
    const resolve = this.#resolveStart;
    this.#resolveStart = null;
    resolve?.(result);
  }

  #update(change: Partial<DesktopSnapshot>): void {
    this.#snapshot = { ...this.#snapshot, ...change };
    this.#onChange();
  }
}
