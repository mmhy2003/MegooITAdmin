import type { Status, Tunnel } from "guacamole-common-js";
import { encodeInstruction } from "@/lib/desktop/protocol";

/**
 * `Guacamole.Tunnel.State`'s values. They are written here because guacamole-common-js is loaded only when a desktop
 * opens, and the tunnel exists before it.
 */
const CONNECTING = 0;
const OPEN = 1;
const CLOSED = 2;
const UNSTABLE = 3;

/** `Guacamole.Status.Code.SERVER_ERROR`, for bytes from the backend that are not Guacamole instructions. */
const SERVER_ERROR = 0x0200;

/**
 * A Guacamole tunnel over the desktop socket, which `Guacamole.Client` drives as its own: it has what the client uses
 * of a `Guacamole.Tunnel`, without extending it. The socket stays the session's: `send` puts one binary frame on it,
 * and the session gives `receive` each binary frame the backend sends. A frame may hold several instructions, or a
 * part of one, a part of a character too; the rest is kept for the next frame. Once disconnected, or after bytes that
 * are not instructions, the tunnel neither sends nor receives anything.
 */
export class DesktopTunnel {
  state: Tunnel.State = CONNECTING;
  uuid: string | null = null;
  receiveTimeout = 15000;
  unstableThreshold = 1500;
  oninstruction: ((opcode: string, args: unknown[]) => void) | null = null;
  onstatechange: ((state: Tunnel.State) => void) | null = null;
  onerror: ((status: Status) => void) | null = null;
  onuuid: ((uuid: string) => void) | null = null;

  private readonly decoder = new TextDecoder();
  private readonly encoder = new TextEncoder();
  private buffer = "";

  constructor(private readonly send: (bytes: Uint8Array) => void) {}

  connect(): void {
    this.setState(OPEN);
  }

  disconnect(): void {
    if (!this.closed()) this.setState(CLOSED);
  }

  isConnected(): boolean {
    return this.state === OPEN || this.state === UNSTABLE;
  }

  /** One instruction, of the opcode and its arguments, as one binary frame. */
  sendMessage(...elements: unknown[]): void {
    if (!this.isConnected() || elements.length === 0) return;
    const [opcode, ...args] = elements.map(String);
    this.send(this.encoder.encode(encodeInstruction(opcode, ...args)));
  }

  /** A binary frame of the backend: each whole instruction goes to `oninstruction`. */
  receive(bytes: Uint8Array): void {
    if (this.closed()) return;
    this.buffer += this.decoder.decode(bytes, { stream: true });
    let start = 0;
    for (;;) {
      const parsed = parseInstruction(this.buffer, start);
      if (parsed === null) break;
      if (parsed === "invalid") {
        this.buffer = "";
        this.disconnect();
        this.onerror?.({ code: SERVER_ERROR, message: "The desktop sent data that is not instructions." } as Status);
        return;
      }
      start = parsed.end;
      const [opcode, ...args] = parsed.elements;
      this.oninstruction?.(opcode, args);
      // A handler may have disconnected the tunnel.
      if (this.closed()) return;
    }
    this.buffer = this.buffer.slice(start);
  }

  private closed(): boolean {
    return this.state === CLOSED;
  }

  private setState(state: Tunnel.State): void {
    this.state = state;
    this.onstatechange?.(state);
  }
}

/**
 * The instruction that starts at `start`, and where it ends: null when the text ends before it does, "invalid" when it
 * is not an instruction. Lengths count code points.
 */
function parseInstruction(text: string, start: number): { elements: string[]; end: number } | null | "invalid" {
  const elements: string[] = [];
  let at = start;
  for (;;) {
    const dot = text.indexOf(".", at);
    if (dot === -1) return /^\d*$/.test(text.slice(at)) ? null : "invalid";
    const digits = text.slice(at, dot);
    if (!/^\d+$/.test(digits)) return "invalid";
    let remaining = Number(digits);
    let end = dot + 1;
    while (remaining > 0 && end < text.length) {
      end += text.codePointAt(end)! > 0xffff ? 2 : 1;
      remaining -= 1;
    }
    if (remaining > 0 || end >= text.length) return null;
    elements.push(text.slice(dot + 1, end));
    const terminator = text[end];
    at = end + 1;
    if (terminator === ";") return { elements, end: at };
    if (terminator !== ",") return "invalid";
  }
}

/** The tunnel as the `Guacamole.Tunnel` a `Guacamole.Client` is constructed with. */
export function asTunnel(tunnel: DesktopTunnel): Tunnel {
  return tunnel as unknown as Tunnel;
}
