import type { Mouse } from "guacamole-common-js";
import type { GuacClientFactory, GuacClientLike } from "@/lib/desktop/session";
import type { DesktopTunnel } from "@/lib/desktop/tunnel";

/** A Guacamole display that draws nothing: its size is set by the test, its scale is kept. */
export class StubDisplay {
  readonly element = document.createElement("div");
  width = 1024;
  height = 768;
  scales: number[] = [];
  onresize: ((width: number, height: number) => void) | null = null;

  getElement(): HTMLElement {
    return this.element;
  }

  getWidth(): number {
    return this.width;
  }

  getHeight(): number {
    return this.height;
  }

  scale(scale: number): void {
    this.scales.push(scale);
  }

  /** The remote screen takes a new size, as a `size` instruction does. */
  resizeTo(width: number, height: number): void {
    this.width = width;
    this.height = height;
    this.onresize?.(width, height);
  }
}

/** An output stream as a `Guacamole.StringWriter` writes it: its blobs (base64) and whether it ended. */
export class StubOutputStream {
  blobs: string[] = [];
  ended = false;
  onack: ((status: unknown) => void) | null = null;

  constructor(readonly mimetype: string) {}

  sendBlob(data: string): void {
    this.blobs.push(data);
  }

  sendEnd(): void {
    this.ended = true;
  }

  /** The blobs decoded as UTF-8 text. */
  text(): string {
    const bytes = Uint8Array.from(this.blobs.map((blob) => atob(blob)).join(""), (c) => c.charCodeAt(0));
    return new TextDecoder().decode(bytes);
  }
}

/** An input stream as a `Guacamole.StringReader` reads it. */
export class StubInputStream {
  onblob: ((data: string) => void) | null = null;
  onend: (() => void) | null = null;

  sendAck(): void {}
}

/**
 * A Guacamole client the test drives by hand. It takes the tunnel as the real one does, keeping every instruction the
 * tunnel gives it, and records what the session sends: pointer states, keys, sizes and clipboard streams.
 */
export class StubGuacClient implements GuacClientLike {
  readonly display = new StubDisplay();
  instructions: string[][] = [];
  mouse: Mouse.State[] = [];
  keys: [0 | 1, number][] = [];
  sizes: [number, number][] = [];
  clipboardStreams: StubOutputStream[] = [];
  connected = 0;
  disconnected = false;
  onclipboard: GuacClientLike["onclipboard"] = null;

  constructor(readonly tunnel: DesktopTunnel) {
    tunnel.oninstruction = (opcode, args) => this.instructions.push([opcode, ...args.map(String)]);
  }

  connect(): void {
    this.connected += 1;
    this.tunnel.connect();
  }

  disconnect(): void {
    this.disconnected = true;
    this.tunnel.disconnect();
  }

  getDisplay(): StubDisplay {
    return this.display;
  }

  sendMouseState(state: Mouse.State): void {
    this.mouse.push(state);
  }

  sendKeyEvent(pressed: 0 | 1, keysym: number): void {
    this.keys.push([pressed, keysym]);
  }

  sendSize(width: number, height: number): void {
    this.sizes.push([width, height]);
  }

  createClipboardStream(mimetype: string) {
    const stream = new StubOutputStream(mimetype);
    this.clipboardStreams.push(stream);
    return stream as unknown as ReturnType<GuacClientLike["createClipboardStream"]>;
  }

  /** The remote desktop's clipboard changes to `text`, sent as a text/plain stream of one blob. */
  remoteClipboard(text: string): void {
    const stream = new StubInputStream();
    this.onclipboard?.(stream as never, "text/plain");
    const bytes = new TextEncoder().encode(text);
    stream.onblob?.(btoa(String.fromCharCode(...bytes)));
    stream.onend?.();
  }
}

/** A factory of stub clients, and every client it made, in order. */
export function stubGuacFactory(): { factory: GuacClientFactory; clients: StubGuacClient[] } {
  const clients: StubGuacClient[] = [];
  const factory: GuacClientFactory = async (tunnel) => {
    const client = new StubGuacClient(tunnel);
    clients.push(client);
    return client;
  };
  return { factory, clients };
}
