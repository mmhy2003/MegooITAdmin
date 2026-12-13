import { NOT_SIGNED_IN_CLOSE } from "@/lib/live-socket";
import { chunks, parseServerMessage, terminalSocketUrl, type OpenMessage } from "@/lib/terminal/protocol";
import { Transfers } from "@/lib/terminal/transfers";

type Disposable = { dispose(): void };

/** What a session needs of an xterm `Terminal`. */
export interface TerminalLike {
  readonly cols: number;
  readonly rows: number;
  open(parent: HTMLElement): void;
  write(data: Uint8Array | string): void;
  focus(): void;
  dispose(): void;
  onData(listener: (data: string) => void): Disposable;
  onBinary(listener: (data: string) => void): Disposable;
  onResize(listener: (size: { cols: number; rows: number }) => void): Disposable;
  /** The selected text, "" when nothing is selected. */
  getSelection(): string;
  onSelectionChange(listener: () => void): Disposable;
}

/** Makes a terminal with its fit addon; `dispose()` disposes both. */
export type TerminalFactory = () => Promise<{ terminal: TerminalLike; fit(): void; dispose(): void }>;

export type TerminalInfo = { serverId: string; serverName: string; account: string; reason: string | null };
export type TerminalState = "connecting" | "connected" | "ended" | "refused" | "failed";
export type StartResult = { ok: true } | { ok: false; detail: string };

/**
 * One terminal as the page reads it. `detail` is the refusal, the failure or the end reason; times are epoch ms.
 * `watchers` is how many Owners watch it now, and `endNote` the note an Owner gave when they ended it.
 * `fileTransfer` is whether its group allowed file transfer when it opened. `selectedLines` is how many lines of the
 * terminal are selected, 0 when none.
 */
export type SessionSnapshot = {
  kind: "terminal";
  id: string;
  info: TerminalInfo;
  state: TerminalState;
  detail: string | null;
  sessionId: string | null;
  idleSeconds: number | null;
  lastInputAt: number | null;
  openedAt: number | null;
  exitStatus: number | null;
  durationSeconds: number | null;
  watchers: number;
  endNote: string | null;
  fileTransfer: boolean;
  selectedLines: number;
};

export type TerminalSessionOptions = {
  createTerminal: TerminalFactory;
  onChange: () => void;
  location?: Pick<Location, "protocol" | "host">;
  now?: () => number;
};

/** How many lines `text` spans; 0 when it is empty. */
export function lineCount(text: string): number {
  return text === "" ? 0 : text.split("\n").length;
}

/** The size of the terminal before it is fitted: the backend opens the PTY at this size. */
const INITIAL_COLS = 80;
const INITIAL_ROWS = 24;

/**
 * One terminal: its socket (see `backend/app/remote/terminal.py`), its xterm and its state. The socket opens with
 * `start()`; the terminal is made on the first `attach()`, and output that comes before is written then. The session
 * ends with its socket: nothing reconnects it.
 */
export class TerminalSession {
  readonly id: string;
  readonly info: TerminalInfo;
  /** The uploads of its Files panel; they outlive the page, as the terminal does. */
  readonly transfers: Transfers;
  readonly #createTerminal: TerminalFactory;
  readonly #onChange: () => void;
  readonly #location: Pick<Location, "protocol" | "host"> | undefined;
  readonly #now: () => number;
  #socket: WebSocket | null = null;
  #resolveStart: ((result: StartResult) => void) | null = null;
  #handle: Awaited<ReturnType<TerminalFactory>> | null = null;
  #creating = false;
  #host: HTMLDivElement | null = null;
  #pending: Uint8Array[] = [];
  #subscriptions: Disposable[] = [];
  #encoder = new TextEncoder();
  /** The size the backend's PTY has. */
  #sentCols = INITIAL_COLS;
  #sentRows = INITIAL_ROWS;
  #disposed = false;
  #snapshot: SessionSnapshot;

  constructor(id: string, info: TerminalInfo, options: TerminalSessionOptions) {
    this.id = id;
    this.info = info;
    this.#createTerminal = options.createTerminal;
    this.#onChange = options.onChange;
    this.#location = options.location;
    this.#now = options.now ?? Date.now;
    this.transfers = new Transfers(() => this.#snapshot.sessionId, () => this.touch());
    this.#snapshot = {
      kind: "terminal",
      id,
      info,
      state: "connecting",
      detail: null,
      sessionId: null,
      idleSeconds: null,
      lastInputAt: null,
      openedAt: null,
      exitStatus: null,
      durationSeconds: null,
      watchers: 0,
      endNote: null,
      fileTransfer: false,
      selectedLines: 0,
    };
  }

  /** Open the socket and ask for the shell. Resolves on `accepted`, `refused` or `failed`, or when the socket closes. */
  start(): Promise<StartResult> {
    const promise = new Promise<StartResult>((resolve) => {
      this.#resolveStart = resolve;
    });
    const socket = new WebSocket(terminalSocketUrl(this.#location ?? window.location));
    socket.binaryType = "arraybuffer";
    this.#socket = socket;
    socket.onopen = () => {
      const open: OpenMessage = {
        type: "open",
        server_id: this.info.serverId,
        account: this.info.account,
        reason: this.info.reason,
        cols: INITIAL_COLS,
        rows: INITIAL_ROWS,
      };
      socket.send(JSON.stringify(open));
    };
    socket.onmessage = (event) => this.#message(event.data);
    socket.onclose = (event) => this.#closed(event.code);
    return promise;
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
    if (this.#handle !== null) this.fit();
    else if (!this.#creating) void this.#create();
  }

  /** Take the terminal out of the page; it keeps its content. */
  detach(): void {
    this.#host?.remove();
  }

  /** Fit the terminal to its element, and tell the backend when the size changed. */
  fit(): void {
    if (this.#handle === null || this.#host?.parentElement == null) return;
    this.#handle.fit();
    this.#sendSize();
  }

  focus(): void {
    this.#handle?.terminal.focus();
  }

  /** Close the socket: the backend ends the shell. */
  disconnect(): void {
    this.#socket?.close();
  }

  /** A file action of this terminal moved the backend's idle clock. */
  touch(): void {
    if (this.#snapshot.state === "connected") this.#update({ lastInputAt: this.#now() });
  }

  /** The text selected in the terminal, "" when none. */
  selection(): string {
    return this.#handle?.terminal.getSelection() ?? "";
  }

  /** The same object until something changes. */
  snapshot(): SessionSnapshot {
    return this.#snapshot;
  }

  /** Final: the socket closes, the terminal goes, and onChange is not called any more. */
  dispose(): void {
    if (this.#disposed) return;
    this.#disposed = true;
    this.#socket?.close();
    this.#socket = null;
    this.#finishStart({ ok: false, detail: "disconnected" });
    for (const subscription of this.#subscriptions) subscription.dispose();
    this.#subscriptions = [];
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
    for (const bytes of this.#pending) terminal.write(bytes);
    this.#pending = [];
    this.#subscriptions = [
      terminal.onData((data) => this.#input(this.#encoder.encode(data))),
      terminal.onBinary((data) => this.#input(Uint8Array.from(data, (c) => c.charCodeAt(0) & 0xff))),
      terminal.onResize(() => this.#sendSize()),
      terminal.onSelectionChange(() => this.#selected(terminal.getSelection())),
    ];
    this.fit();
  }

  #message(data: unknown): void {
    if (this.#disposed) return;
    const m = parseServerMessage(data);
    if (m === null) return;
    switch (m.type) {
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
          openedAt: now,
          lastInputAt: now,
          fileTransfer: m.file_transfer,
        });
        this.#sendSize();
        return;
      }
      case "data":
        if (this.#handle !== null) this.#handle.terminal.write(m.bytes);
        else this.#pending.push(m.bytes);
        return;
      case "active":
        this.#update({ lastInputAt: this.#now() });
        return;
      case "watchers":
        this.#update({ watchers: m.count });
        return;
      case "ended":
        this.#update({
          state: "ended",
          detail: m.reason,
          exitStatus: m.exit_status,
          durationSeconds: m.duration_seconds,
          endNote: m.note,
        });
        return;
    }
  }

  #closed(code: number): void {
    this.#socket = null;
    if (this.#disposed) return;
    const state = this.#snapshot.state;
    if (state === "connecting") {
      const detail = code === NOT_SIGNED_IN_CLOSE ? "signed_out" : "unreachable";
      this.#update({ state: "failed", detail });
      this.#finishStart({ ok: false, detail });
    } else if (state === "connected") {
      this.#update({ state: "ended", detail: code === NOT_SIGNED_IN_CLOSE ? "signed_out" : "disconnected" });
    }
  }

  #input(bytes: Uint8Array): void {
    const socket = this.#socket;
    if (this.#snapshot.state !== "connected" || socket?.readyState !== WebSocket.OPEN) return;
    for (const part of chunks(bytes)) socket.send(part);
    this.#update({ lastInputAt: this.#now() });
  }

  /** Send `resize` once connected, when the terminal's size is not the PTY's. */
  #sendSize(): void {
    const terminal = this.#handle?.terminal;
    const socket = this.#socket;
    if (terminal === undefined || this.#snapshot.state !== "connected" || socket?.readyState !== WebSocket.OPEN) return;
    if (terminal.cols === this.#sentCols && terminal.rows === this.#sentRows) return;
    this.#sentCols = terminal.cols;
    this.#sentRows = terminal.rows;
    socket.send(JSON.stringify({ type: "resize", cols: terminal.cols, rows: terminal.rows }));
  }

  #selected(text: string): void {
    const lines = lineCount(text);
    if (lines !== this.#snapshot.selectedLines) this.#update({ selectedLines: lines });
  }

  #finishStart(result: StartResult): void {
    const resolve = this.#resolveStart;
    this.#resolveStart = null;
    resolve?.(result);
  }

  #update(change: Partial<SessionSnapshot>): void {
    this.#snapshot = { ...this.#snapshot, ...change };
    this.#onChange();
  }
}
