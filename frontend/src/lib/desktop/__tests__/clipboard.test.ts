import { describe, expect, it, vi } from "vitest";
import { canUseBrowserClipboard, CLIPBOARD_MAX, ClipboardSync, fitsClipboard } from "@/lib/desktop/clipboard";

type Nav = Parameters<typeof canUseBrowserClipboard>[0];

function nav(states: Record<string, PermissionState> | null, clipboard: object | undefined = clipboardStub()): Nav {
  const permissions =
    states === null
      ? undefined
      : {
          query: vi.fn(async ({ name }: { name: string }) => {
            if (!(name in states)) throw new TypeError("unknown permission");
            return { state: states[name] };
          }),
        };
  return { clipboard, permissions } as unknown as Nav;
}

function clipboardStub() {
  return { readText: vi.fn(async () => ""), writeText: vi.fn(async () => undefined) };
}

function pasteEvent(text: string): ClipboardEvent {
  const event = new Event("paste", { cancelable: true }) as ClipboardEvent;
  const clipboardData = { getData: (type: string) => (type === "text/plain" ? text : "") };
  Object.defineProperty(event, "clipboardData", { value: clipboardData });
  return event;
}

describe("fitsClipboard", () => {
  it("counts the text's UTF-8 bytes against 256 KiB", () => {
    expect(CLIPBOARD_MAX).toBe(262_144);
    expect(fitsClipboard("a".repeat(CLIPBOARD_MAX))).toBe(true);
    expect(fitsClipboard("a".repeat(CLIPBOARD_MAX + 1))).toBe(false);
    expect(fitsClipboard("é".repeat(CLIPBOARD_MAX / 2 + 1))).toBe(false);
  });
});

describe("canUseBrowserClipboard", () => {
  it("is allowed when both permissions are granted or still to be asked", async () => {
    const allowed = canUseBrowserClipboard(nav({ "clipboard-read": "prompt", "clipboard-write": "granted" }));
    await expect(allowed).resolves.toBe(true);
  });

  it("is not allowed when a permission is denied", async () => {
    const allowed = canUseBrowserClipboard(nav({ "clipboard-read": "denied", "clipboard-write": "granted" }));
    await expect(allowed).resolves.toBe(false);
  });

  it("is not allowed without the clipboard API, the permissions API, or a known permission", async () => {
    await expect(canUseBrowserClipboard(nav({ "clipboard-read": "granted" }, undefined))).resolves.toBe(false);
    await expect(canUseBrowserClipboard(nav(null))).resolves.toBe(false);
    await expect(canUseBrowserClipboard(nav({}))).resolves.toBe(false);
  });
});

describe("ClipboardSync", () => {
  it("writes the remote text to the browser's clipboard when allowed, once per text", async () => {
    const clipboard = clipboardStub();
    const sync = new ClipboardSync(clipboard, vi.fn());
    sync.setAllowed(true);
    sync.remote("hello");
    sync.remote("hello");
    sync.remote(null);
    expect(clipboard.writeText).toHaveBeenCalledTimes(1);
    expect(clipboard.writeText).toHaveBeenCalledWith("hello");
  });

  it("does nothing with the remote text when not allowed", () => {
    const clipboard = clipboardStub();
    const sync = new ClipboardSync(clipboard, vi.fn());
    sync.remote("hello");
    expect(clipboard.writeText).not.toHaveBeenCalled();
  });

  it("does nothing without a browser clipboard", () => {
    const sync = new ClipboardSync(undefined, vi.fn());
    sync.setAllowed(true);
    expect(() => sync.remote("hello")).not.toThrow();
  });

  it("ignores a write the browser refuses", async () => {
    const clipboard = { writeText: vi.fn(async () => Promise.reject(new Error("not focused"))) };
    const sync = new ClipboardSync(clipboard, vi.fn());
    sync.setAllowed(true);
    sync.remote("hello");
    await Promise.resolve();
    expect(clipboard.writeText).toHaveBeenCalled();
  });

  it("sends pasted text and keeps the browser's paste from going further", () => {
    const send = vi.fn();
    const sync = new ClipboardSync(undefined, send);
    const event = pasteEvent("pasted");
    expect(sync.paste(event)).toBe("sent");
    expect(send).toHaveBeenCalledWith("pasted");
    expect(event.defaultPrevented).toBe(true);
  });

  it("refuses pasted text over the limit, and ignores a paste without text", () => {
    const send = vi.fn();
    const sync = new ClipboardSync(undefined, send);
    expect(sync.paste(pasteEvent("a".repeat(CLIPBOARD_MAX + 1)))).toBe("too_long");
    expect(sync.paste(pasteEvent(""))).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });
});
