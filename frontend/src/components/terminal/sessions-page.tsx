"use client";

import { X } from "lucide-react";
import Link from "next/link";
import { DesktopPane } from "@/components/desktop/desktop-pane";
import { TerminalPane } from "@/components/terminal/terminal-pane";
import { useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { Badge } from "@/components/ui/badge";
import type { TerminalState } from "@/lib/terminal/session";

const TAB_CLASSES = {
  selected: "-mb-px flex items-center gap-2 border-b-2 border-primary py-2 pr-1 pl-3 text-sm font-semibold",
  other:
    "-mb-px flex items-center gap-2 border-b-2 border-transparent py-2 pr-1 pl-3 text-sm text-muted-foreground hover:text-foreground",
};

const STATES: Record<TerminalState, { label: string; dot: string }> = {
  connecting: { label: "Connecting", dot: "bg-amber" },
  connected: { label: "Connected", dot: "bg-green" },
  ended: { label: "Ended", dot: "bg-muted-foreground" },
  refused: { label: "Refused", dot: "bg-pink" },
  failed: { label: "Failed", dot: "bg-pink" },
};

/** The Sessions page: this browser tab's terminals and desktops as tabs, opened from a server's page. */
export function SessionsPage() {
  const store = useTerminalStore();
  const { sessions, activeId } = useTerminals();
  const active = sessions.find((s) => s.id === activeId);

  if (sessions.length === 0) {
    return (
      <p className="text-muted-foreground">
        No terminals or desktops open. Open one from a{" "}
        <Link href="/servers" className="text-primary underline underline-offset-4">
          server&apos;s page
        </Link>
        .
      </p>
    );
  }
  return (
    <div className="flex min-h-[calc(100svh-8rem)] flex-col gap-3">
      <div role="tablist" aria-label="Sessions" className="flex gap-1 overflow-x-auto border-b">
        {sessions.map((s) => {
          const selected = s.id === activeId;
          const { label, dot } = STATES[s.state];
          const account = s.kind === "terminal" ? s.info.account : s.info.accountLabel;
          return (
            <div key={s.id} className={selected ? TAB_CLASSES.selected : TAB_CLASSES.other}>
              <button
                type="button"
                role="tab"
                id={`terminal-tab-${s.id}`}
                aria-selected={selected}
                aria-controls="terminal-tab-panel"
                className="flex items-center gap-2 whitespace-nowrap"
                onClick={() => store.select(s.id)}
              >
                <span aria-hidden className={`size-2 rounded-full ${dot}`} />
                <span>{s.info.serverName}</span>
                <span className="font-mono text-muted-foreground">{account}</span>
                {s.kind === "desktop" && (
                  <Badge variant="outline" className="px-1 py-0 text-[10px]">
                    {s.info.protocol.toUpperCase()}
                  </Badge>
                )}
                <span className="sr-only">{label}</span>
              </button>
              <button
                type="button"
                aria-label={`Close ${s.info.serverName} as ${account}`}
                className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
                onClick={() => store.close(s.id)}
              >
                <X aria-hidden className="size-3.5" />
              </button>
            </div>
          );
        })}
      </div>
      {active && (
        <div
          role="tabpanel"
          id="terminal-tab-panel"
          aria-labelledby={`terminal-tab-${active.id}`}
          className="flex min-h-0 flex-1 flex-col"
        >
          {active.kind === "terminal" ? (
            <TerminalPane key={active.id} snapshot={active} />
          ) : (
            <DesktopPane key={active.id} snapshot={active} />
          )}
        </div>
      )}
    </div>
  );
}
