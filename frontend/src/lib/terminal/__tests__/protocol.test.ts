import { describe, expect, it } from "vitest";
import {
  chunks,
  ENDED_TEXTS,
  endedText,
  FAILED_TEXTS,
  failedText,
  PASTE_CHUNK,
  parseServerMessage,
  REFUSED_TEXTS,
  refusedText,
  terminalSocketUrl,
} from "@/lib/terminal/protocol";

const REFUSED = [
  "not_found",
  "forbidden",
  "not_an_ssh_server",
  "host_key_not_pinned",
  "host_key_changed",
  "account_not_allowed",
  "too_many_sessions",
  "outside_allowed_hours",
  "reason_required",
  "second_factor_required",
  "invalid_message",
];
const FAILED = ["unreachable", "key_refused", "ssh_error", "host_key_changed", "vault_unavailable"];
const ENDED = [
  "exited",
  "disconnected",
  "idle",
  "signed_out",
  "forbidden",
  "not_found",
  "account_not_allowed",
  "connection_lost",
  "error",
  "backend_restarted",
  "terminated",
  "recording_failed",
  "recording_limit",
];

describe("terminalSocketUrl", () => {
  it("uses ws on http and wss on https, on the page's own host", () => {
    expect(terminalSocketUrl({ protocol: "http:", host: "localhost:3000" })).toBe("ws://localhost:3000/api/ws/terminal");
    expect(terminalSocketUrl({ protocol: "https:", host: "admin.example" })).toBe("wss://admin.example/api/ws/terminal");
  });
});

describe("parseServerMessage", () => {
  it("reads each control message", () => {
    expect(parseServerMessage(JSON.stringify({ type: "refused", detail: "forbidden" }))).toEqual({
      type: "refused",
      detail: "forbidden",
    });
    expect(parseServerMessage(JSON.stringify({ type: "accepted" }))).toEqual({ type: "accepted" });
    expect(parseServerMessage(JSON.stringify({ type: "failed", detail: "key_refused" }))).toEqual({
      type: "failed",
      detail: "key_refused",
    });
    expect(parseServerMessage(JSON.stringify({ type: "opened", session_id: "s1", idle_seconds: 900 }))).toEqual({
      type: "opened",
      session_id: "s1",
      idle_seconds: 900,
      file_transfer: false,
    });
    expect(
      parseServerMessage(JSON.stringify({ type: "ended", reason: "exited", exit_status: 0, duration_seconds: 12 })),
    ).toEqual({ type: "ended", reason: "exited", exit_status: 0, duration_seconds: 12, note: null });
    expect(parseServerMessage(JSON.stringify({ type: "watchers", count: 2 }))).toEqual({ type: "watchers", count: 2 });
  });

  it("reads file_transfer of opened, false from an older backend that does not send it", () => {
    expect(
      parseServerMessage(JSON.stringify({ type: "opened", session_id: "s1", idle_seconds: 900, file_transfer: true })),
    ).toEqual({ type: "opened", session_id: "s1", idle_seconds: 900, file_transfer: true });
    expect(parseServerMessage(JSON.stringify({ type: "opened", session_id: "s1", idle_seconds: 900 }))).toMatchObject({
      file_transfer: false,
    });
  });

  it("reads active", () => {
    expect(parseServerMessage(JSON.stringify({ type: "active" }))).toEqual({ type: "active" });
  });

  it("reads the note of ended, or null when there is none", () => {
    expect(
      parseServerMessage(
        JSON.stringify({ type: "ended", reason: "terminated", exit_status: null, duration_seconds: 5, note: "Leaving" }),
      ),
    ).toEqual({ type: "ended", reason: "terminated", exit_status: null, duration_seconds: 5, note: "Leaving" });
    expect(parseServerMessage(JSON.stringify({ type: "ended", reason: "terminated", note: 3 }))).toMatchObject({
      note: null,
    });
  });

  it("reads a binary frame as output bytes", () => {
    const buffer = new Uint8Array([104, 105]).buffer;
    expect(parseServerMessage(buffer)).toEqual({ type: "data", bytes: new Uint8Array([104, 105]) });
  });

  it("gives null for bad JSON, an unknown type or a missing field", () => {
    expect(parseServerMessage("{not json")).toBeNull();
    expect(parseServerMessage(JSON.stringify({ type: "lines" }))).toBeNull();
    expect(parseServerMessage(JSON.stringify(["accepted"]))).toBeNull();
    expect(parseServerMessage(JSON.stringify(null))).toBeNull();
    expect(parseServerMessage(JSON.stringify({ type: "refused" }))).toBeNull();
    expect(parseServerMessage(JSON.stringify({ type: "opened", session_id: "s1" }))).toBeNull();
    expect(parseServerMessage(JSON.stringify({ type: "watchers", count: "2" }))).toBeNull();
    expect(parseServerMessage(JSON.stringify({ type: "watchers" }))).toBeNull();
    expect(parseServerMessage(42)).toBeNull();
  });
});

describe("chunks", () => {
  it("cuts a paste into frames of PASTE_CHUNK bytes", () => {
    const bytes = new Uint8Array(40000).map((_, i) => i % 251);
    const parts = chunks(bytes);
    expect(PASTE_CHUNK).toBe(16384);
    expect(parts.map((p) => p.length)).toEqual([16384, 16384, 7232]);
    expect(parts[2][0]).toBe(bytes[32768]);
  });

  it("gives nothing for an empty input, and one frame for a short one", () => {
    expect(chunks(new Uint8Array(0))).toEqual([]);
    expect(chunks(new Uint8Array([1, 2]), 4)).toEqual([new Uint8Array([1, 2])]);
  });
});

describe("texts", () => {
  it("has a text for every detail and reason", () => {
    expect(Object.keys(REFUSED_TEXTS).sort()).toEqual([...REFUSED].sort());
    expect(Object.keys(FAILED_TEXTS).sort()).toEqual([...FAILED].sort());
    expect(Object.keys(ENDED_TEXTS).sort()).toEqual([...ENDED].sort());
    for (const d of REFUSED) expect(refusedText(d)).toMatch(/\.$/);
    for (const d of FAILED) expect(failedText(d)).toMatch(/\.$/);
    for (const r of ENDED) expect(endedText(r)).toMatch(/\.$/);
  });

  it("falls back to a general text, also for names on Object's prototype", () => {
    expect(refusedText("something_new")).toBe("The terminal could not be opened.");
    expect(failedText("toString")).toBe("The connection to the server failed.");
    expect(endedText("constructor")).toBe("The session ended.");
  });

  it("says the platform's key was refused", () => {
    expect(failedText("key_refused")).toMatch(/platform's key/);
  });

  it("says the platform's SSH key waits for the vault", () => {
    expect(failedText("vault_unavailable")).toBe(
      "The platform's SSH key cannot be read right now: the vault is not answering. Try again in a moment.",
    );
  });

  it("says an Owner ended the session, or that its recording stopped it", () => {
    expect(endedText("terminated")).toBe("An Owner ended this session.");
    expect(endedText("recording_failed")).toBe("The session ended because its recording could not be written.");
    expect(endedText("recording_limit")).toBe("The session ended because its recording reached the size limit.");
  });

  it("words the limit and the hours plainly", () => {
    expect(refusedText("too_many_sessions")).toBe("You have 10 terminals open. Close one first.");
    expect(refusedText("outside_allowed_hours")).toBe("Terminals on this group are allowed only during its hours.");
  });
});
