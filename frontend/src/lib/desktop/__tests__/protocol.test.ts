import { describe, expect, it } from "vitest";
import {
  DESKTOP_ENDED_TEXTS,
  DESKTOP_FAILED_TEXTS,
  DESKTOP_PATH,
  DESKTOP_REFUSED_TEXTS,
  DESKTOP_WATCH_PATH,
  desktopEndedText,
  desktopFailedText,
  desktopRefusedText,
  desktopSocketUrl,
  encodeInstruction,
  parseDesktopMessage,
  RECORDING_MARKER,
} from "@/lib/desktop/protocol";

const REFUSED = [
  "not_found",
  "forbidden",
  "desktop_off",
  "host_key_not_pinned",
  "host_key_changed",
  "account_not_allowed",
  "too_many_sessions",
  "outside_allowed_hours",
  "reason_required",
  "second_factor_required",
  "invalid_message",
];
const FAILED = [
  "unreachable",
  "sign_in_refused",
  "host_key_changed",
  "guacd_unavailable",
  "desktop_error",
  "undecryptable",
  "vault_unavailable",
  "client_failed",
  "signed_out",
];
const ENDED = [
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
  "server_closed",
  "session_conflict",
  "desktop_off",
  "host_key_changed",
];

describe("desktopSocketUrl", () => {
  it("uses ws on http and wss on https, on the page's own host", () => {
    expect(desktopSocketUrl({ protocol: "http:", host: "localhost:3000" })).toBe("ws://localhost:3000/api/ws/desktop");
    expect(desktopSocketUrl({ protocol: "https:", host: "admin.example" })).toBe("wss://admin.example/api/ws/desktop");
  });

  it("takes another path, the watch socket's", () => {
    expect(DESKTOP_PATH).toBe("/api/ws/desktop");
    expect(desktopSocketUrl({ protocol: "https:", host: "admin.example" }, DESKTOP_WATCH_PATH)).toBe(
      "wss://admin.example/api/ws/desktop/watch",
    );
  });
});

describe("parseDesktopMessage", () => {
  it("reads a binary frame as instructions", () => {
    // Of this realm: jsdom's TextEncoder gives a Uint8Array whose buffer `instanceof ArrayBuffer` does not know.
    const bytes = Uint8Array.from(new TextEncoder().encode("4.sync,1.0;"));
    expect(parseDesktopMessage(bytes.buffer)).toEqual({ type: "instructions", bytes });
  });

  it("reads each control message", () => {
    const parse = (m: unknown) => parseDesktopMessage(JSON.stringify(m));
    expect(parse({ type: "refused", detail: "desktop_off" })).toEqual({ type: "refused", detail: "desktop_off" });
    expect(parse({ type: "accepted" })).toEqual({ type: "accepted" });
    expect(parse({ type: "failed", detail: "sign_in_refused" })).toEqual({ type: "failed", detail: "sign_in_refused" });
    expect(
      parse({ type: "opened", session_id: "s1", protocol: "rdp", idle_seconds: 900, clipboard: true, drive: true }),
    ).toEqual({ type: "opened", session_id: "s1", protocol: "rdp", idle_seconds: 900, clipboard: true, drive: true });
    expect(parse({ type: "watchers", count: 2 })).toEqual({ type: "watchers", count: 2 });
    expect(parse({ type: "active" })).toEqual({ type: "active" });
    expect(parse({ type: "ended", reason: "terminated", duration_seconds: 12, note: "Maintenance" })).toEqual({
      type: "ended",
      reason: "terminated",
      duration_seconds: 12,
      note: "Maintenance",
    });
  });

  it("reads opened's switches as false and ended's missing fields as their defaults", () => {
    expect(
      parseDesktopMessage(JSON.stringify({ type: "opened", session_id: "s1", protocol: "vnc", idle_seconds: 60 })),
    ).toEqual({ type: "opened", session_id: "s1", protocol: "vnc", idle_seconds: 60, clipboard: false, drive: false });
    expect(parseDesktopMessage(JSON.stringify({ type: "ended", reason: "idle" }))).toEqual({
      type: "ended",
      reason: "idle",
      duration_seconds: 0,
      note: null,
    });
  });

  it("is null for anything else", () => {
    expect(parseDesktopMessage("not json")).toBeNull();
    expect(parseDesktopMessage(JSON.stringify([1, 2]))).toBeNull();
    expect(parseDesktopMessage(JSON.stringify({ type: "data" }))).toBeNull();
    expect(parseDesktopMessage(JSON.stringify({ type: "refused" }))).toBeNull();
    expect(parseDesktopMessage(JSON.stringify({ type: "opened", session_id: "s1", idle_seconds: 9 }))).toBeNull();
    expect(
      parseDesktopMessage(JSON.stringify({ type: "opened", session_id: "s1", protocol: "ssh", idle_seconds: 9 })),
    ).toBeNull();
    expect(parseDesktopMessage(JSON.stringify({ type: "watchers" }))).toBeNull();
    expect(parseDesktopMessage(JSON.stringify({ type: "ended" }))).toBeNull();
    expect(parseDesktopMessage(42)).toBeNull();
    expect(parseDesktopMessage(new Blob(["x"]))).toBeNull();
  });
});

describe("encodeInstruction", () => {
  it("prefixes each element with its length", () => {
    expect(encodeInstruction("mouse", "10", "20", "1")).toBe("5.mouse,2.10,2.20,1.1;");
    expect(encodeInstruction("nop")).toBe("3.nop;");
    expect(encodeInstruction("clipboard", "")).toBe("9.clipboard,0.;");
  });

  it("counts code points, not UTF-16 units or bytes", () => {
    expect(encodeInstruction("blob", "é😀a")).toBe("4.blob,3.é😀a;");
  });

  it("ends with the marker the replay looks for", () => {
    expect(encodeInstruction("megoo-end")).toBe(RECORDING_MARKER);
  });
});

describe("texts", () => {
  it("has a text for every detail and reason the backend sends", () => {
    for (const detail of REFUSED) expect(desktopRefusedText(detail)).toBe(DESKTOP_REFUSED_TEXTS[detail as never]);
    for (const detail of FAILED) expect(desktopFailedText(detail)).toBe(DESKTOP_FAILED_TEXTS[detail as never]);
    for (const reason of ENDED) expect(desktopEndedText(reason)).toBe(DESKTOP_ENDED_TEXTS[reason as never]);
    expect(Object.keys(DESKTOP_REFUSED_TEXTS).sort()).toEqual([...REFUSED].sort());
    expect(Object.keys(DESKTOP_FAILED_TEXTS).sort()).toEqual([...FAILED].sort());
    expect(Object.keys(DESKTOP_ENDED_TEXTS).sort()).toEqual([...ENDED].sort());
  });

  it("speaks of desktops, the certificate and the account's password", () => {
    expect(desktopRefusedText("forbidden")).toBe("You do not have Connect desktop on this server's group.");
    expect(desktopRefusedText("desktop_off")).toBe(
      "This server has no desktop: add a desktop account, or a VNC port for a Linux server.",
    );
    expect(desktopRefusedText("host_key_not_pinned")).toMatch(/certificate/);
    expect(desktopRefusedText("host_key_changed")).toMatch(/certificate/);
    expect(desktopFailedText("sign_in_refused")).toBe("The server refused the account's password.");
    expect(desktopFailedText("host_key_changed")).toMatch(/^The server presented another certificate/);
    expect(desktopFailedText("guacd_unavailable")).toBe("The desktop service (guacd) is not running.");
    expect(desktopFailedText("undecryptable")).toBe(
      "The account's password cannot be read any more. An Admin must set it again.",
    );
    expect(desktopFailedText("vault_unavailable")).toBe(
      "The account's password cannot be read right now: the vault is not answering. Try again in a moment.",
    );
    expect(desktopFailedText("client_failed")).toBe(
      "This page could not show the desktop. Reload the page and connect again.",
    );
    expect(desktopFailedText("signed_out")).toBe("You were signed out.");
    expect(desktopEndedText("server_closed")).toBe(
      "The desktop was closed on the server, or you signed out of Windows.",
    );
    expect(desktopEndedText("session_conflict")).toBe("Another sign-in took over this Windows session.");
  });

  it("does not take the terminal's exited, nor inherited keys", () => {
    expect(desktopEndedText("exited")).toBe("The session ended.");
    expect(desktopRefusedText("toString")).toBe("The desktop could not be opened.");
  });

  it("falls back for a detail or reason a newer backend sends", () => {
    expect(desktopRefusedText("something_new")).toBe("The desktop could not be opened.");
    expect(desktopFailedText("something_new")).toBe("The connection to the server failed.");
    expect(desktopEndedText("something_new")).toBe("The session ended.");
  });
});
