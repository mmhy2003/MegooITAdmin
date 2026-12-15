"use client";

import "@xterm/xterm/css/xterm.css";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { SendToAssistant } from "@/components/assistant/send-to-assistant";
import { FilesPanel } from "@/components/terminal/files-panel";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { countdown, idleLeft, WARN_BEFORE_IDLE } from "@/lib/terminal/policy";
import { endedText, failedText, refusedText } from "@/lib/terminal/protocol";
import { lineCount, type SessionSnapshot } from "@/lib/terminal/session";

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
 * One terminal of the Sessions page: the info bar, the idle warning, whether an Owner watches, the terminal itself
 * and, once it is not connected, what happened. The terminal is attached while the pane is shown and detached, not
 * disposed, when it goes, and takes the keyboard while its pane is the focused one. When its group allows file
 * transfer, the Files button opens the Files panel beside the terminal (below it on a narrow screen). "Send to
 * assistant" attaches the selected text to a chat as evidence.
 */
export function TerminalPane({ snapshot, focused }: { snapshot: SessionSnapshot; focused: boolean }) {
  const store = useTerminalStore();
  const ref = useRef<HTMLDivElement>(null);
  const { id, info, state } = snapshot;
  const connected = state === "connected";
  const now = useNow(connected);
  const [filesOpen, setFilesOpen] = useState(false);

  useEffect(() => {
    const session = store.terminal(id);
    const el = ref.current;
    if (session === undefined || el === null) return;
    session.attach(el);
    const observer = new ResizeObserver(() => session.fit());
    observer.observe(el);
    return () => {
      observer.disconnect();
      session.detach();
    };
  }, [store, id]);

  useEffect(() => {
    if (focused) store.terminal(id)?.focus();
  }, [store, id, focused]);

  // The terminal's width changes with the panel.
  useEffect(() => {
    store.terminal(id)?.fit();
  }, [store, id, filesOpen]);

  const left =
    connected && snapshot.lastInputAt !== null && snapshot.idleSeconds !== null
      ? idleLeft(snapshot.lastInputAt, snapshot.idleSeconds, now)
      : null;
  const openFor = snapshot.openedAt === null ? 0 : Math.max(0, Math.floor((now - snapshot.openedAt) / 1000));

  const selected = () => {
    const text = store.terminal(id)?.selection() ?? "";
    if (text === "") return [];
    return [{
      kind: "terminal" as const,
      remoteSessionId: snapshot.sessionId,
      alertId: null,
      serverId: info.serverId,
      serverName: info.serverName,
      label: `Terminal as ${info.account}`,
      text,
      lines: lineCount(text),
    }];
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <section aria-label="Session" className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border bg-card px-4 py-2 text-sm">
        <dl className="flex min-w-0 flex-1 flex-wrap gap-x-6 gap-y-1">
          <Item term="Server">{info.serverName}</Item>
          <Item term="Account" mono>{info.account}</Item>
          <Item term="Reason">{info.reason ?? "None given"}</Item>
          {connected && (
            <div className="flex gap-1.5">
              <dt className="sr-only">Time open</dt>
              <dd className="tabular-nums text-muted-foreground">{`Open ${countdown(openFor)}`}</dd>
            </div>
          )}
        </dl>
        {connected && <Badge variant="outline">Recorded</Badge>}
        <SendToAssistant
          pieces={selected}
          disabledReason={snapshot.selectedLines === 0 ? "Select text in the terminal first" : null}
        />
        {snapshot.fileTransfer && (
          <Button variant="outline" size="sm" aria-pressed={filesOpen} onClick={() => setFilesOpen((open) => !open)}>
            Files
          </Button>
        )}
        {connected && (
          <Button variant="outline" size="sm" onClick={() => store.terminal(id)?.disconnect()}>
            Disconnect
          </Button>
        )}
      </section>
      {left !== null && left <= WARN_BEFORE_IDLE && (
        <p role="status" className="rounded-lg border border-amber px-4 py-2 text-sm">
          {`Ends in ${countdown(left)} without typing.`}
        </p>
      )}
      {snapshot.watchers > 0 && (
        <p role="status" className="rounded-lg border border-violet px-4 py-2 text-sm">
          An Owner is watching this session.
        </p>
      )}
      <div className="flex min-h-0 flex-1 flex-col gap-2 lg:flex-row">
        <div className="relative min-h-80 min-w-0 flex-1 overflow-hidden rounded-lg border bg-background p-2">
          <div ref={ref} data-testid="terminal" className="h-full w-full" />
          <Overlay snapshot={snapshot} />
        </div>
        {snapshot.fileTransfer && filesOpen && <FilesPanel snapshot={snapshot} />}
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

/** Over the terminal: connecting, or why the terminal is no longer connected, with what can be done. */
function Overlay({ snapshot }: { snapshot: SessionSnapshot }) {
  const store = useTerminalStore();
  const titleId = useId();
  const { id, info, state, detail } = snapshot;
  if (state === "connected") return null;
  if (state === "connecting") {
    return (
      <Cover>
        <p className="text-muted-foreground">{`Connecting to ${info.serverName} as ${info.account}…`}</p>
      </Cover>
    );
  }
  const ended = state === "ended";
  const text = ended ? endedText(detail ?? "") : state === "refused" ? refusedText(detail ?? "") : failedText(detail ?? "");
  return (
    <Cover>
      <div role="alertdialog" aria-labelledby={titleId} className="max-w-md space-y-3 rounded-lg border bg-card p-6 shadow-sm">
        <h2 id={titleId} className="text-lg font-semibold">
          {ended ? "Session ended" : "Could not connect"}
        </h2>
        <p>{text}</p>
        {ended && detail === "terminated" && snapshot.endNote && <p>{`Note: ${snapshot.endNote}`}</p>}
        {ended && (
          <p className="text-sm text-muted-foreground">
            {snapshot.exitStatus !== null && <span className="mr-4">{`Exit status ${snapshot.exitStatus}`}</span>}
            <span>{`Lasted ${countdown(snapshot.durationSeconds ?? 0)}`}</span>
          </p>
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
