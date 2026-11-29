import { vi } from "vitest";

/**
 * A WebSocket the test drives by hand: it never connects. Every text frame sent is kept as parsed JSON in `sent`, and
 * every binary frame as a copy in `binary`.
 */
export class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly url: string;
  readyState = FakeWebSocket.CONNECTING;
  binaryType: BinaryType = "blob";
  sent: unknown[] = [];
  binary: Uint8Array[] = [];
  closedByClient = false;
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string | ArrayBufferView | ArrayBuffer): void {
    if (typeof data === "string") this.sent.push(JSON.parse(data));
    else if (data instanceof ArrayBuffer) this.binary.push(new Uint8Array(data.slice(0)));
    else this.binary.push(new Uint8Array(data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength)));
  }

  /** Closing from the browser always reports a normal close (1000). */
  close(): void {
    this.closedByClient = true;
    this.finish(1000);
  }

  /** The server accepts the connection. */
  open(): void {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  /** The server sends `obj` as JSON, or a string as it is. */
  receive(obj: unknown): void {
    const data = typeof obj === "string" ? obj : JSON.stringify(obj);
    this.onmessage?.(new MessageEvent("message", { data }));
  }

  /** The server sends `bytes` as a binary frame, delivered as an ArrayBuffer of its own. */
  receiveBinary(bytes: Uint8Array): void {
    this.onmessage?.(new MessageEvent("message", { data: bytes.slice().buffer }));
  }

  /** The server closes the connection with `code`. */
  drop(code: number): void {
    this.finish(code);
  }

  private finish(code: number): void {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.(new CloseEvent("close", { code }));
  }
}

/** Put FakeWebSocket in place of the global WebSocket, with no instances yet. */
export function installFakeWebSocket(): typeof FakeWebSocket {
  FakeWebSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeWebSocket);
  return FakeWebSocket;
}
