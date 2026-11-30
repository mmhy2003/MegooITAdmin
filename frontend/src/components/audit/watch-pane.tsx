"use client";

import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { watchText, WatchSession, type WatchSessionOptions, type WatchSnapshot } from "@/lib/terminal/watch";
import { createViewXterm, type ViewTerminalFactory } from "@/lib/terminal/xterm";

export type WatchFactory = (sessionId: string, options: WatchSessionOptions) => WatchSession;

const newWatch: WatchFactory = (sessionId, options) => new WatchSession(sessionId, options);

/** Ends of a watch that are the watch's own: the session itself may go on. */
const WATCH_ONLY_ENDS = new Set(["too_slow", "signed_out", "disconnected"]);

/** Whether the watch stopped because the session ended, so its recording can be read. */
function sessionEnded({ state, detail }: WatchSnapshot): boolean {
  if (state === "ended") return !WATCH_ONLY_ENDS.has(detail ?? "");
  return state === "refused" && detail === "not_live";
}

type Props = {
  sessionId: string;
  createTerminal?: ViewTerminalFactory;
  createWatch?: WatchFactory;
  /** Called once when the watched session ends. */
  onSessionEnded?: () => void;
};

/** An Owner's read-only view of a live terminal, at the person's terminal size; the pane scrolls when it is wider. */
export function WatchPane({ sessionId, createTerminal = createViewXterm, createWatch = newWatch, onSessionEnded }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [snapshot, setSnapshot] = useState<WatchSnapshot>({ state: "connecting", detail: null, cols: null, rows: null });
  // The latest callback, so a new one from the page does not call it again for the same end.
  const ended = useRef(onSessionEnded);
  useEffect(() => {
    ended.current = onSessionEnded;
  });

  useEffect(() => {
    const watch = createWatch(sessionId, { createTerminal, onChange: () => setSnapshot(watch.snapshot()) });
    watch.start();
    if (ref.current !== null) watch.attach(ref.current);
    return () => watch.dispose();
  }, [sessionId, createTerminal, createWatch]);

  useEffect(() => {
    if (sessionEnded(snapshot)) ended.current?.();
  }, [snapshot]);

  const { state, detail } = snapshot;
  return (
    <section aria-label="Watch" className="space-y-2">
      <p role="status" className="text-sm">
        {state === "connecting" && <span className="text-muted-foreground">Connecting…</span>}
        {state === "watching" && <Badge variant="outline">Watching, read-only</Badge>}
        {(state === "ended" || state === "refused") && watchText(detail ?? "")}
      </p>
      <div className="overflow-auto rounded-lg border bg-background p-2">
        <div ref={ref} data-testid="terminal" className="w-max" />
      </div>
    </section>
  );
}
