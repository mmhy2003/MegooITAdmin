import { beforeEach, describe, expect, it } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";

beforeEach(() => {
  installFakeWebSocket();
});

describe("FakeWebSocket binary frames", () => {
  it("keeps strings as parsed JSON and binary frames as copies", () => {
    const ws = new FakeWebSocket("ws://x/api/ws/terminal");
    const bytes = new Uint8Array([104, 105]);
    ws.send(JSON.stringify({ type: "open" }));
    ws.send(bytes);
    ws.send(new Uint8Array([1, 2, 3]).buffer);
    bytes[0] = 0;

    expect(ws.sent).toEqual([{ type: "open" }]);
    expect(ws.binary).toEqual([new Uint8Array([104, 105]), new Uint8Array([1, 2, 3])]);
  });

  it("delivers received bytes as an ArrayBuffer of their own", () => {
    const ws = new FakeWebSocket("ws://x/");
    ws.binaryType = "arraybuffer";
    const got: unknown[] = [];
    ws.onmessage = (event) => got.push(event.data);
    const bytes = new Uint8Array([7, 8]);

    ws.receiveBinary(bytes);
    bytes[0] = 0;

    expect(got[0]).toBeInstanceOf(ArrayBuffer);
    expect(new Uint8Array(got[0] as ArrayBuffer)).toEqual(new Uint8Array([7, 8]));
  });

  it("has an onerror handler and a binaryType like the browser's", () => {
    const ws = new FakeWebSocket("ws://x/");
    expect(ws.binaryType).toBe("blob");
    expect(ws.onerror).toBeNull();
  });
});
