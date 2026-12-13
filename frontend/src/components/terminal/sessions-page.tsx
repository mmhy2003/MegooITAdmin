"use client";

import { Columns2, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { DesktopPane } from "@/components/desktop/desktop-pane";
import { ChatTabPane } from "@/components/sessions/chat-tab-pane";
import { ConnectMenu } from "@/components/sessions/connect-menu";
import { LogTabPane } from "@/components/sessions/log-tab-pane";
import { SplitPanes } from "@/components/sessions/split-panes";
import { TerminalPane } from "@/components/terminal/terminal-pane";
import { useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { Badge } from "@/components/ui/badge";
import { useIsWide } from "@/hooks/use-wide";
import { apiFetch } from "@/lib/api";
import type { ChatTabState } from "@/lib/assistant/tab";
import { logTabTitle, type LogTabStatus } from "@/lib/logs/tab";
import type { Server } from "@/lib/servers";
import type { TerminalState } from "@/lib/terminal/session";
import type { TabSnapshot } from "@/lib/terminal/store";

const TAB_CLASSES = {
  focused: "-mb-px flex items-center gap-2 border-b-2 border-primary py-2 pr-1 pl-3 text-sm font-semibold",
  shown: "-mb-px flex items-center gap-2 border-b-2 border-primary/40 py-2 pr-1 pl-3 text-sm",
  hidden:
    "-mb-px flex items-center gap-2 border-b-2 border-transparent py-2 pr-1 pl-3 text-sm text-muted-foreground hover:text-foreground",
};

// A disabled ⧉ still takes the pointer, so its title says why.
const ICON_BUTTON_CLASSES =
  "rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40";

const PANE_CLASSES = "flex min-h-0 flex-1 flex-col rounded-lg border p-1";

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

const CHAT_STATES: Record<ChatTabState, { label: string; dot: string }> = {
  new: { label: "New chat", dot: "bg-muted-foreground" },
  working: { label: "Working", dot: "bg-cyan" },
  waiting_approval: { label: "Waiting for approval", dot: "bg-amber" },
  idle: { label: "Idle", dot: "bg-green" },
  ended: { label: "Ended", dot: "bg-muted-foreground" },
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
  if (s.kind === "chat") {
    return { ...CHAT_STATES[s.state], title: s.title, detail: "", badge: "CHAT", close: `Close chat ${s.title}` };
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

/**
 * The server a tab is on, by id: a log tab's first source's, a chat's server it was opened on; null for a log tab with
 * no sources or a chat about no server.
 */
function tabServerId(s: TabSnapshot): string | null {
  if (s.kind === "logs") return logTabTitle(s.view, []).serverId;
  if (s.kind === "chat") return s.about?.serverId ?? null;
  return s.info.serverId;
}

/** Why a tab's ⧉ can't be pressed, or null when it can. */
function besideBlocked(shown: boolean, shownCount: number): string | null {
  if (shown) return shownCount === 1 ? "The only pane shown" : null;
  return shownCount >= 3 ? "Three panes are shown already" : null;
}

/**
 * The Sessions page: this browser tab's terminals, desktops, log streams and chats as tabs, opened from a server's
 * page, with up to three of them side by side on a wide screen and the focused one alone on a narrow one.
 */
export function SessionsPage() {
  const store = useTerminalStore();
  const { sessions, activeId, shownIds, sizes } = useTerminals();
  const wide = useIsWide();
  // The servers, for the names of log tabs, the viewer's sources and the +; read once there are tabs, and again
  // whenever the + opens, so it offers what the person may open now.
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

  function reread() {
    apiFetch<Server[]>("/servers").then(setServers, () => {});
  }

  if (!hasTabs) {
    return (
      <p className="text-muted-foreground">
        No terminals, desktops, log streams or chats open. Open one from a{" "}
        <Link href="/servers" className="text-primary underline underline-offset-4">
          server&apos;s page
        </Link>
        .
      </p>
    );
  }

  // A narrow screen shows the focused pane alone; the split stays in the store for when it is wide again.
  const ids = wide ? shownIds : activeId === null ? [] : [activeId];
  const panes = sessions.filter((s) => ids.includes(s.id));
  const onResize = (next: number[]) => store.resize(next);
  const focusedTab = sessions.find((s) => s.id === activeId);
  const focusedServerId = focusedTab ? tabServerId(focusedTab) : null;
  // Gone, or not visible to this person: the + offers only another server.
  const focusedServer = (servers ?? []).find((s) => s.id === focusedServerId) ?? null;
  const pane = (s: TabSnapshot) => {
    const focused = s.id === activeId;
    return (
      <div
        key={s.id}
        role="tabpanel"
        id={`session-panel-${s.id}`}
        aria-labelledby={`session-tab-${s.id}`}
        className={`${PANE_CLASSES} ${focused ? "border-ring" : "border-transparent"}`}
        onPointerDownCapture={() => store.focus(s.id)}
        onFocusCapture={() => store.focus(s.id)}
      >
        {s.kind === "terminal" ? (
          <TerminalPane snapshot={s} focused={focused} />
        ) : s.kind === "desktop" ? (
          <DesktopPane snapshot={s} focused={focused} />
        ) : s.kind === "logs" ? (
          <LogTabPane snapshot={s} servers={servers ?? []} />
        ) : (
          <ChatTabPane snapshot={s} />
        )}
      </div>
    );
  };
  return (
    <div className="flex min-h-[calc(100svh-8rem)] flex-col gap-3">
      <div role="tablist" aria-label="Sessions" className="flex gap-1 overflow-x-auto border-b">
        {sessions.map((s) => {
          const shown = shownIds.includes(s.id);
          const { label, dot, title, detail, badge, close } = tabFace(s, servers ?? []);
          const blocked = besideBlocked(shown, shownIds.length);
          return (
            <div
              key={s.id}
              className={s.id === activeId ? TAB_CLASSES.focused : shown ? TAB_CLASSES.shown : TAB_CLASSES.hidden}
            >
              <button
                type="button"
                role="tab"
                id={`session-tab-${s.id}`}
                aria-selected={shown}
                aria-controls={`session-panel-${s.id}`}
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
              {wide && (
                <button
                  type="button"
                  aria-pressed={shown}
                  aria-label={`Show ${title || detail} beside`}
                  title={blocked ?? undefined}
                  disabled={blocked !== null}
                  className={ICON_BUTTON_CLASSES}
                  onClick={() => store.toggleShown(s.id)}
                >
                  <Columns2 aria-hidden className="size-3.5" />
                </button>
              )}
              <button
                type="button"
                aria-label={close}
                className={ICON_BUTTON_CLASSES}
                onClick={() => store.close(s.id)}
              >
                <X aria-hidden className="size-3.5" />
              </button>
            </div>
          );
        })}
        <div className="flex items-center">
          <ConnectMenu variant="plus" server={focusedServer} onOpenChange={(open) => open && reread()} />
        </div>
      </div>
      {/* Any use of the panes counts as watching: the shown log tabs tell their workers (at most once a minute). */}
      <div
        className="flex min-h-0 flex-1 flex-col"
        onPointerDownCapture={() => store.active()}
        onKeyDownCapture={() => store.active()}
        onWheelCapture={() => store.active()}
      >
        {wide ? (
          <SplitPanes panes={panes.map((s) => ({ id: s.id, node: pane(s) }))} sizes={sizes} onResize={onResize} />
        ) : (
          panes.map(pane)
        )}
      </div>
    </div>
  );
}
