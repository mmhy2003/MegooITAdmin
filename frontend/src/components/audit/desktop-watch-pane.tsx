"use client";

import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { GuacClientFactory } from "@/lib/desktop/session";
import {
  desktopWatchText,
  DesktopWatchSession,
  type DesktopWatchSessionOptions,
  type DesktopWatchSnapshot,
} from "@/lib/desktop/watch";

export type DesktopWatchFactory = (sessionId: string, options: DesktopWatchSessionOptions) => DesktopWatchSession;

const newWatch: DesktopWatchFactory = (sessionId, options) => new DesktopWatchSession(sessionId, options);

/** Ends of a watch that are the watch's own: the desktop itself may go on. */
const WATCH_ONLY_ENDS = new Set([
  "too_slow",
  "signed_out",
  "disconnected",
  "desktop_error",
  "client_failed",
  "connection_lost",
]);

/**
 * guacd dropped the watcher and the desktop did not end within the backend's grace, or the desktop itself ended with
 * the same reason: only the session says which.
 */
function maybeEnded({ state, detail }: DesktopWatchSnapshot): boolean {
  return state === "ended" && detail === "connection_lost";
}

/** Whether the watch stopped because the desktop ended, so its recording can be read. */
function sessionEnded({ state, detail }: DesktopWatchSnapshot): boolean {
  if (state === "ended") return !WATCH_ONLY_ENDS.has(detail ?? "");
  return state === "refused" && detail === "not_live";
}

type Props = {
  sessionId: string;
  createGuacClient?: GuacClientFactory;
  createWatch?: DesktopWatchFactory;
  /** Called once when the watched desktop ends, or may have ended: the page reads the session again. */
  onSessionEnded?: () => void;
  /** The Owner asks to end the desktop: the page asks to confirm. */
  onEnd?: () => void;
};

/**
 * An Owner's read-only view of a live desktop (mockup screen 8): the screen scaled down to fit the pane, and the End
 * session button until the desktop ends, even when the watch itself was refused or stopped. No keyboard or pointer
 * reaches the desktop.
 */
export function DesktopWatchPane({ sessionId, createGuacClient, createWatch = newWatch, onSessionEnded, onEnd }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [snapshot, setSnapshot] = useState<DesktopWatchSnapshot>({ state: "connecting", detail: null });
  // The latest callback, so a new one from the page does not call it again for the same end.
  const ended = useRef(onSessionEnded);
  useEffect(() => {
    ended.current = onSessionEnded;
  });

  useEffect(() => {
    const el = ref.current;
    const watch = createWatch(sessionId, { createGuacClient, onChange: () => setSnapshot(watch.snapshot()) });
    watch.start();
    if (el === null) return () => watch.dispose();
    watch.attach(el);
    const observer = new ResizeObserver(() => watch.fit(el.clientWidth, el.clientHeight));
    observer.observe(el);
    return () => {
      observer.disconnect();
      watch.dispose();
    };
  }, [sessionId, createGuacClient, createWatch]);

  useEffect(() => {
    if (sessionEnded(snapshot) || maybeEnded(snapshot)) ended.current?.();
  }, [snapshot]);

  const { state, detail } = snapshot;
  const live = state === "connecting" || state === "watching";
  const over = sessionEnded(snapshot);
  return (
    <section aria-label="Watch" className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p role="status" className="text-sm">
          {state === "connecting" && <span className="text-muted-foreground">Connecting…</span>}
          {state === "watching" && <Badge variant="outline">Watching read-only</Badge>}
          {!live && desktopWatchText(detail ?? "")}
        </p>
        {!over && onEnd && (
          <Button variant="destructive" size="sm" onClick={onEnd}>
            End session
          </Button>
        )}
      </div>
      <div
        ref={ref}
        data-testid="desktop-watch"
        className="aspect-video w-full overflow-hidden rounded-lg border bg-black"
      />
    </section>
  );
}
