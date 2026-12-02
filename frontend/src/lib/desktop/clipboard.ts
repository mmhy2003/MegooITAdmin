/**
 * The clipboard of a desktop whose group allows it: text only, at most 256 KiB, as the backend holds one clipboard
 * stream. The clipboard box always works; where the browser grants clipboard access, the remote desktop's copies also
 * reach the browser's clipboard, and text pasted into the screen reaches the desktop.
 */

/** The most bytes of UTF-8 one clipboard use carries. */
export const CLIPBOARD_MAX = 262_144;

/** Whether `text` fits one clipboard use. */
export function fitsClipboard(text: string): boolean {
  return new TextEncoder().encode(text).length <= CLIPBOARD_MAX;
}

type ClipboardNavigator = {
  clipboard?: Partial<Pick<Clipboard, "readText" | "writeText">>;
  permissions?: Pick<Permissions, "query">;
};

/**
 * Whether the browser offers its clipboard: both calls exist and neither permission is denied. A browser that does
 * not know the permissions has no clipboard for the desktop.
 */
export async function canUseBrowserClipboard(nav: ClipboardNavigator = navigator): Promise<boolean> {
  const { clipboard, permissions } = nav;
  if (typeof clipboard?.readText !== "function" || typeof clipboard.writeText !== "function") return false;
  if (permissions === undefined) return false;
  try {
    const states = await Promise.all(
      (["clipboard-read", "clipboard-write"] as const).map((name) =>
        permissions.query({ name: name as PermissionName }),
      ),
    );
    return states.every((status) => status.state === "granted" || status.state === "prompt");
  } catch {
    return false;
  }
}

/** What a paste into the screen did: sent the text, refused it as too long, or nothing (no text). */
export type PasteResult = "sent" | "too_long" | null;

/**
 * Keeps the browser's clipboard and the remote desktop's in step. `send` puts text on the remote clipboard;
 * the browser's clipboard is written only once `setAllowed(true)`.
 */
export class ClipboardSync {
  readonly #clipboard: Pick<Clipboard, "writeText"> | undefined;
  readonly #send: (text: string) => void;
  #allowed = false;
  #written: string | null = null;

  constructor(clipboard: Pick<Clipboard, "writeText"> | undefined, send: (text: string) => void) {
    this.#clipboard = clipboard;
    this.#send = send;
  }

  setAllowed(allowed: boolean): void {
    this.#allowed = allowed;
  }

  /** The remote desktop copied `text`: write it to the browser's clipboard, once. A refused write is left. */
  remote(text: string | null): void {
    if (text === null || !this.#allowed || this.#clipboard === undefined || text === this.#written) return;
    this.#written = text;
    this.#clipboard.writeText(text).catch(() => undefined);
  }

  /** Text pasted into the screen goes to the remote clipboard, unless it is too long. */
  paste(event: ClipboardEvent): PasteResult {
    const text = event.clipboardData?.getData("text/plain") ?? "";
    if (text === "") return null;
    event.preventDefault();
    if (!fitsClipboard(text)) return "too_long";
    this.#send(text);
    return "sent";
  }
}
