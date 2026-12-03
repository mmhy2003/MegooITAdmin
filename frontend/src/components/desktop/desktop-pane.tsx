"use client";

import { type ClipboardEvent, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { ClipboardBox } from "@/components/desktop/clipboard-box";
import { DrivePanel } from "@/components/desktop/drive-panel";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { canUseBrowserClipboard, ClipboardSync } from "@/lib/desktop/clipboard";
import { desktopEndedText, desktopFailedText, desktopRefusedText } from "@/lib/desktop/protocol";
import { DesktopSession, type DesktopSnapshot } from "@/lib/desktop/session";
import { countdown, idleLeft } from "@/lib/terminal/policy";

/** The time, re-read every second while `ticking`. */
function useNow(ticking: boolean): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!ticking) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [ticking]);
  return now;
}

/**
 * One desktop of the Sessions page: the toolbar, whether an Owner watches, the remote screen and, once it is not
 * connected, what happened. The screen is attached while the pane is shown and detached, not disposed, when it goes;
 * the desktop follows the size of its element and takes the keyboard while its pane is the focused one. When the
 * group allows them, the toolbar opens the clipboard box and the Shared drive panel beside the screen, and the
 * clipboard follows the browser's where the browser allows it.
 */
export function DesktopPane({ snapshot, focused }: { snapshot: DesktopSnapshot; focused: boolean }) {
  const store = useTerminalStore();
  const ref = useRef<HTMLDivElement>(null);
  const { id, info, state } = snapshot;
  const connected = state === "connected";
  const now = useNow(connected);
  const [clipboardOpen, setClipboardOpen] = useState(false);
  const [driveOpen, setDriveOpen] = useState(false);
  const [pasteRefused, setPasteRefused] = useState(false);
  const desktop = () => {
    const session = store.session(id);
    return session instanceof DesktopSession ? session : undefined;
  };
  const sync = useMemo(
    () =>
      new ClipboardSync(navigator.clipboard, (text) => {
        const session = store.session(id);
        if (session instanceof DesktopSession) session.sendClipboard(text);
      }),
    [store, id],
  );
  const clipboard = connected && snapshot.clipboard;

  useEffect(() => {
    if (!clipboard) return;
    let live = true;
    void canUseBrowserClipboard().then((allowed) => {
      if (live) sync.setAllowed(allowed);
    });
    return () => {
      live = false;
      sync.setAllowed(false);
    };
  }, [sync, clipboard]);

  useEffect(() => {
    sync.remote(snapshot.remoteClipboard);
  }, [sync, snapshot.remoteClipboard]);

  useEffect(() => {
    const session = store.session(id);
    const el = ref.current;
    if (!(session instanceof DesktopSession) || el === null) return;
    session.attach(el);
    const observer = new ResizeObserver(() => session.fit(el.clientWidth, el.clientHeight));
    observer.observe(el);
    return () => {
      observer.disconnect();
      session.detach();
    };
  }, [store, id]);

  useEffect(() => {
    const session = store.session(id);
    if (focused && session instanceof DesktopSession) session.focus();
  }, [store, id, focused]);

  function paste(e: ClipboardEvent) {
    if (!clipboard) return;
    const result = sync.paste(e.nativeEvent);
    if (result === null) return;
    setPasteRefused(result === "too_long");
    if (result === "too_long") setClipboardOpen(true);
  }

  const left =
    connected && snapshot.lastInputAt !== null && snapshot.idleSeconds !== null
      ? Math.min(snapshot.idleSeconds, idleLeft(snapshot.lastInputAt, snapshot.idleSeconds, now))
      : null;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <section
        aria-label="Desktop"
        className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border bg-card px-4 py-2 text-sm"
      >
        <dl className="flex min-w-0 flex-1 flex-wrap items-center gap-x-6 gap-y-1">
          <Item term="Server">{info.serverName}</Item>
          <Item term="Account" mono>{info.accountLabel}</Item>
          {left !== null && (
            <div className="flex gap-1.5">
              <dt className="sr-only">Idle time left</dt>
              <dd className="tabular-nums text-muted-foreground">{`Idle ${countdown(left)}`}</dd>
            </div>
          )}
        </dl>
        <Badge variant="outline">{info.protocol.toUpperCase()}</Badge>
        {connected && <Badge variant="outline">Recorded</Badge>}
        {connected && (
          <>
            <Button variant="outline" size="sm" onClick={() => desktop()?.sendCtrlAltDel()}>
              Ctrl+Alt+Del
            </Button>
            {snapshot.clipboard && (
              <Button
                variant="outline"
                size="sm"
                aria-pressed={clipboardOpen}
                onClick={() => setClipboardOpen((o) => !o)}
              >
                Clipboard
              </Button>
            )}
            {snapshot.drive && (
              <Button variant="outline" size="sm" aria-pressed={driveOpen} onClick={() => setDriveOpen((o) => !o)}>
                Shared drive
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={() => desktop()?.disconnect()}>
              Disconnect
            </Button>
          </>
        )}
      </section>
      {snapshot.watchers > 0 && (
        <p role="status" className="rounded-lg border border-violet px-4 py-2 text-sm">
          An Owner is watching this desktop.
        </p>
      )}
      <div className="flex min-h-0 flex-1 flex-col gap-2 lg:flex-row">
        <div className="relative min-h-80 min-w-0 flex-1 overflow-hidden rounded-lg border bg-background">
          <div ref={ref} data-testid="desktop" className="h-full w-full" onPaste={paste} />
          <Overlay snapshot={snapshot} />
        </div>
        {clipboard && clipboardOpen && <ClipboardBox snapshot={snapshot} pasteRefused={pasteRefused} />}
        {connected && snapshot.drive && driveOpen && <DrivePanel snapshot={snapshot} />}
      </div>
    </div>
  );
}

function Item({ term, mono = false, children }: { term: string; mono?: boolean; children: string }) {
  return (
    <div className="flex min-w-0 gap-1.5">
      <dt className="text-muted-foreground">{term}</dt>
      <dd className={mono ? "truncate font-mono" : "truncate"}>{children}</dd>
    </div>
  );
}

/** Over the screen: connecting, or why the desktop is no longer connected, with what can be done. */
function Overlay({ snapshot }: { snapshot: DesktopSnapshot }) {
  const store = useTerminalStore();
  const titleId = useId();
  const { id, info, state, detail } = snapshot;
  if (state === "connected") return null;
  if (state === "connecting") {
    return (
      <Cover>
        <p className="text-muted-foreground">{`Connecting to ${info.serverName} as ${info.accountLabel}…`}</p>
      </Cover>
    );
  }
  const ended = state === "ended";
  const text = ended
    ? desktopEndedText(detail ?? "")
    : state === "refused"
      ? desktopRefusedText(detail ?? "")
      : desktopFailedText(detail ?? "");
  return (
    <Cover>
      <div
        role="alertdialog"
        aria-labelledby={titleId}
        className="max-w-md space-y-3 rounded-lg border bg-card p-6 shadow-sm"
      >
        <h2 id={titleId} className="text-lg font-semibold">
          {ended ? "Session ended" : "Could not connect"}
        </h2>
        <p>{text}</p>
        {ended && detail === "terminated" && snapshot.endNote && <p>{`Note: ${snapshot.endNote}`}</p>}
        {ended && (
          <p className="text-sm text-muted-foreground">{`Lasted ${countdown(snapshot.durationSeconds ?? 0)}`}</p>
        )}
        <div className="flex gap-2">
          {ended && <Button onClick={() => void store.reconnect(id)}>Reconnect</Button>}
          <Button variant="outline" onClick={() => store.close(id)}>
            Close
          </Button>
        </div>
      </div>
    </Cover>
  );
}

function Cover({ children }: { children: ReactNode }) {
  return <div className="absolute inset-0 flex items-center justify-center bg-background/80 p-4">{children}</div>;
}
