"use client";

import { X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { DesktopPane } from "@/components/desktop/desktop-pane";
import { LogTabPane } from "@/components/sessions/log-tab-pane";
import { TerminalPane } from "@/components/terminal/terminal-pane";
import { useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { Badge } from "@/components/ui/badge";
import { apiFetch } from "@/lib/api";
import { logTabTitle, type LogTabStatus } from "@/lib/logs/tab";
import type { Server } from "@/lib/servers";
import type { TerminalState } from "@/lib/terminal/session";
import type { TabSnapshot } from "@/lib/terminal/store";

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

const LOG_STATES: Record<LogTabStatus, { label: string; dot: string }> = {
  empty: { label: "No sources", dot: "bg-muted-foreground" },
  connecting: { label: "Connecting", dot: "bg-amber" },
  live: { label: "Live", dot: "bg-green" },
  paused: { label: "Paused", dot: "bg-muted-foreground" },
  ended: { label: "Ended", dot: "bg-pink" },
};

const BADGE_CLASSES = "px-1 py-0 text-[10px]";

/** What a tab's button and close button show: its state, its title and the close button's label. */
function tabFace(s: TabSnapshot, servers: Server[]) {
  if (s.kind === "logs") {
    const { server, source } = logTabTitle(s.view, servers);
    return {
      ...LOG_STATES[s.status],
      title: server,
      detail: source,
      badge: "LOGS",
      close: `Close logs of ${server || source}`,
    };
  }
  const account = s.kind === "terminal" ? s.info.account : s.info.accountLabel;
  return {
    ...STATES[s.state],
    title: s.info.serverName,
    detail: account,
    badge: s.kind === "desktop" ? s.info.protocol.toUpperCase() : null,
    close: `Close ${s.info.serverName} as ${account}`,
  };
}

/** The Sessions page: this browser tab's terminals, desktops and log streams as tabs, opened from a server's page. */
export function SessionsPage() {
  const store = useTerminalStore();
  const { sessions, activeId } = useTerminals();
  const active = sessions.find((s) => s.id === activeId);
  // The servers, for the names of log tabs and the viewer's sources; read once there are tabs.
  const [servers, setServers] = useState<Server[] | null>(null);
  const hasTabs = sessions.length > 0;
  useEffect(() => {
    if (!hasTabs || servers !== null) return;
    let live = true;
    apiFetch<Server[]>("/servers").then(
      (list) => live && setServers(list),
      () => live && setServers([]),
    );
    return () => {
      live = false;
    };
  }, [hasTabs, servers]);

  if (!hasTabs) {
    return (
      <p className="text-muted-foreground">
        No terminals, desktops or log streams open. Open one from a{" "}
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
          const { label, dot, title, detail, badge, close } = tabFace(s, servers ?? []);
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
                {title && <span>{title}</span>}
                <span className="font-mono text-muted-foreground">{detail}</span>
                {badge && (
                  <Badge variant="outline" className={BADGE_CLASSES}>
                    {badge}
                  </Badge>
                )}
                <span className="sr-only">{label}</span>
              </button>
              <button
                type="button"
                aria-label={close}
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
            <TerminalPane key={active.id} snapshot={active} focused={true} />
          ) : active.kind === "desktop" ? (
            <DesktopPane key={active.id} snapshot={active} focused={true} />
          ) : (
            <LogTabPane key={active.id} snapshot={active} servers={servers ?? []} />
          )}
        </div>
      )}
    </div>
  );
}
