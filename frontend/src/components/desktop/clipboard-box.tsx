"use client";

import { useId, useState } from "react";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { fitsClipboard } from "@/lib/desktop/clipboard";
import { DesktopSession, type DesktopSnapshot } from "@/lib/desktop/session";
import { cn } from "@/lib/utils";

/**
 * The clipboard box of a desktop whose group allows the clipboard (mockup screen 4): the text the desktop last copied,
 * and text to send to its clipboard, at most 256 KiB. `pasteRefused` says a paste into the screen was too long.
 */
export function ClipboardBox({
  snapshot,
  pasteRefused = false,
}: {
  snapshot: DesktopSnapshot;
  pasteRefused?: boolean;
}) {
  const store = useTerminalStore();
  const fieldId = useId();
  const [text, setText] = useState(snapshot.remoteClipboard ?? "");
  const [shown, setShown] = useState(snapshot.remoteClipboard);
  const [sent, setSent] = useState(false);
  // The desktop copied something new: the box shows it.
  if (snapshot.remoteClipboard !== shown) {
    setShown(snapshot.remoteClipboard);
    setText(snapshot.remoteClipboard ?? "");
    setSent(false);
  }
  const tooLong = !fitsClipboard(text);

  function send() {
    const session = store.session(snapshot.id);
    if (!(session instanceof DesktopSession)) return;
    session.sendClipboard(text);
    setSent(true);
  }

  return (
    <section aria-label="Clipboard" className="flex flex-col gap-2 rounded-lg border bg-card p-3 lg:w-80">
      <Label htmlFor={fieldId}>Clipboard text</Label>
      <textarea
        id={fieldId}
        rows={6}
        aria-invalid={tooLong || undefined}
        className={cn(
          "w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-2 font-mono text-base shadow-xs",
          "transition-[color,box-shadow] outline-none md:text-sm dark:bg-input/30",
          "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
          "aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40",
        )}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          setSent(false);
        }}
      />
      {tooLong && <Alert variant="destructive">This text is longer than 256 KiB, so it cannot be sent.</Alert>}
      {pasteRefused && <Alert variant="destructive">The pasted text is longer than 256 KiB, so it was not sent.</Alert>}
      <div className="flex items-center gap-2">
        <Button size="sm" disabled={text === "" || tooLong} onClick={send}>
          Send to desktop
        </Button>
        {sent && (
          <p role="status" className="text-sm text-muted-foreground">
            Sent to the desktop&apos;s clipboard.
          </p>
        )}
      </div>
      <p className="text-sm text-muted-foreground">
        Each use of the clipboard is audited with its direction and size, never its content.
      </p>
    </section>
  );
}
