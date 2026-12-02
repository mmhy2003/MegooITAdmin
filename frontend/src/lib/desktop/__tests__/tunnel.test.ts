import { describe, expect, it, vi } from "vitest";
import { asTunnel, DesktopTunnel } from "@/lib/desktop/tunnel";

const OPEN = 1;
const CLOSED = 2;

const encode = (text: string) => new TextEncoder().encode(text);
const decode = (bytes: Uint8Array) => new TextDecoder().decode(bytes);

/** A tunnel whose sent frames and received instructions are kept. */
function tunnel() {
  const sent: Uint8Array[] = [];
  const received: [string, unknown[]][] = [];
  const t = new DesktopTunnel((bytes) => sent.push(bytes));
  t.oninstruction = (opcode, args) => received.push([opcode, args]);
  return { t, sent, received };
}

describe("DesktopTunnel", () => {
  it("is open once connected, and calls onstatechange", () => {
    const { t } = tunnel();
    const states: number[] = [];
    t.onstatechange = (state) => states.push(state);
    expect(t.isConnected()).toBe(false);
    t.connect();
    expect(t.state).toBe(OPEN);
    expect(t.isConnected()).toBe(true);
    expect(states).toEqual([OPEN]);
  });

  it("sends each message as one binary frame of one instruction", () => {
    const { t, sent } = tunnel();
    t.connect();
    t.sendMessage("mouse", 10, 20, 1);
    t.sendMessage("key", 65307, 1);
    expect(sent.map(decode)).toEqual(["5.mouse,2.10,2.20,1.1;", "3.key,5.65307,1.1;"]);
  });

  it("counts code points when it sends multi-byte text", () => {
    const { t, sent } = tunnel();
    t.connect();
    t.sendMessage("blob", "0", "é😀");
    expect(decode(sent[0])).toBe("4.blob,1.0,2.é😀;");
  });

  it("calls oninstruction for each instruction of a frame", () => {
    const { t, received } = tunnel();
    t.connect();
    t.receive(encode("4.size,1.0,4.1024,3.768;4.sync,1.0;"));
    expect(received).toEqual([
      ["size", ["0", "1024", "768"]],
      ["sync", ["0"]],
    ]);
  });

  it("joins an instruction split across frames, inside an element and inside a character", () => {
    const { t, received } = tunnel();
    t.connect();
    const bytes = encode("4.name,3.é😀,;2.ok;5.hello");
    t.receive(bytes.subarray(0, 9));
    expect(received).toEqual([]);
    t.receive(bytes.subarray(9, 12));
    expect(received).toEqual([]);
    t.receive(bytes.subarray(12, 19));
    expect(received).toEqual([["name", ["é😀,"]]]);
    t.receive(bytes.subarray(19));
    t.receive(encode(",1.x;"));
    expect(received).toEqual([
      ["name", ["é😀,"]],
      ["ok", []],
      ["hello", ["x"]],
    ]);
  });

  it("stops sending and receiving after disconnect", () => {
    const { t, sent, received } = tunnel();
    const states: number[] = [];
    t.onstatechange = (state) => states.push(state);
    t.connect();
    t.disconnect();
    expect(t.state).toBe(CLOSED);
    expect(t.isConnected()).toBe(false);
    t.sendMessage("disconnect");
    t.receive(encode("4.sync,1.0;"));
    expect(sent).toEqual([]);
    expect(received).toEqual([]);
    expect(states).toEqual([OPEN, CLOSED]);
  });

  it("delivers nothing more of a frame once a handler disconnects", () => {
    const { t, received } = tunnel();
    t.oninstruction = (opcode, args) => {
      received.push([opcode, args]);
      t.disconnect();
    };
    t.connect();
    t.receive(encode("10.disconnect;4.sync,1.0;"));
    expect(received).toEqual([["disconnect", []]]);
  });

  it("closes with an error on bytes that are not instructions", () => {
    const { t, received } = tunnel();
    const onerror = vi.fn();
    t.onerror = onerror;
    t.connect();
    t.receive(encode("4.sync,1.0;x.nope;"));
    expect(received).toEqual([["sync", ["0"]]]);
    expect(t.state).toBe(CLOSED);
    expect(onerror).toHaveBeenCalledOnce();
    t.receive(encode("4.sync,1.0;"));
    expect(received).toHaveLength(1);
  });

  it("has what a Guacamole.Client reads of a tunnel", () => {
    const { t } = tunnel();
    const guac = asTunnel(t);
    expect(guac.uuid).toBeNull();
    expect(guac.receiveTimeout).toBeGreaterThan(0);
    expect(guac.unstableThreshold).toBeGreaterThan(0);
    expect(guac.onuuid).toBeNull();
    expect(guac.onerror).toBeNull();
  });
});
