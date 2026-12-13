"use client";

import { Plus } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useRefresh } from "@/hooks/use-refresh";
import { listSessions, type SessionItem, type SessionPage, type SessionState } from "@/lib/assistant/api";
import { cn } from "@/lib/utils";

export const SESSION_STATES: Record<SessionState, { label: string; className: string }> = {
  working: { label: "Working", className: "border-cyan text-cyan-ink" },
  waiting_approval: { label: "Waiting for approval", className: "border-amber text-amber-ink" },
  idle: { label: "Idle", className: "text-muted-foreground" },
  ended: { label: "Ended", className: "text-muted-foreground" },
};

type Props = {
  selectedId: string | null;
  onSelect: (id: string) => void;
  /** Start a new chat; null when the person may not. */
  onNewChat: (() => void) | null;
  /** A change re-reads the list at once, as after a new chat's first message. */
  reload: number;
};

/**
 * A fresh first page in place of the first page the list has: the older pages loaded with Load more stay, and so does
 * their cursor.
 */
function withFirstPage(list: SessionPage, page: SessionPage, pagesLoaded: number): SessionPage {
  if (pagesLoaded <= 1 || page.next_before === null) return page;
  const cursor = page.next_before;
  const fresh = new Set(page.items.map((item) => item.id));
  const older = list.items.filter((item) => !fresh.has(item.id) && item.last_message_at <= cursor);
  return { items: [...page.items, ...older], next_before: list.next_before };
}

/** The person's own agent sessions, newest first, read again every 15 seconds. */
export function SessionList({ selectedId, onSelect, onNewChat, reload }: Props) {
  const [list, setList] = useState<SessionPage | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  // How many pages the list holds: a refresh replaces only the first.
  const pages = useRef(0);

  const refresh = useCallback(() => {
    listSessions(undefined).then(
      (page) => {
        setList((current) => (current === null ? page : withFirstPage(current, page, pages.current)));
        pages.current = Math.max(pages.current, 1);
      },
      () => setList((current) => current ?? { items: [], next_before: null }),
    );
  }, []);

  useEffect(() => refresh(), [refresh, reload]);
  useRefresh(refresh, true);

  function loadMore() {
    if (list?.next_before == null) return;
    setLoadingMore(true);
    listSessions(list.next_before).then(
      (page) => {
        setList((current) => {
          const known = new Set((current?.items ?? []).map((item) => item.id));
          return {
            items: [...(current?.items ?? []), ...page.items.filter((item) => !known.has(item.id))],
            next_before: page.next_before,
          };
        });
        pages.current += 1;
        setLoadingMore(false);
      },
      () => setLoadingMore(false),
    );
  }

  return (
    <nav aria-label="Agent sessions" className="flex min-h-0 flex-col gap-2">
      {onNewChat !== null && (
        <Button type="button" size="sm" onClick={onNewChat}>
          <Plus aria-hidden />
          New chat
        </Button>
      )}
      {list !== null && list.items.length === 0 && (
        <p className="p-2 text-sm text-muted-foreground">No agent sessions yet.</p>
      )}
      <ul className="flex min-h-0 flex-col gap-1 overflow-y-auto">
        {list?.items.map((item) => (
          <li key={item.id}>
            <SessionButton item={item} selected={item.id === selectedId} onSelect={onSelect} />
          </li>
        ))}
      </ul>
      {list?.next_before != null && (
        <Button type="button" size="sm" variant="ghost" disabled={loadingMore} onClick={loadMore}>
          Load more
        </Button>
      )}
    </nav>
  );
}

function SessionButton({
  item,
  selected,
  onSelect,
}: {
  item: SessionItem;
  selected: boolean;
  onSelect: (id: string) => void;
}) {
  const state = SESSION_STATES[item.state];
  return (
    <button
      type="button"
      aria-current={selected ? "true" : undefined}
      className={cn(
        "flex w-full flex-col items-start gap-1 rounded-md border p-2 text-left text-sm hover:bg-accent",
        selected ? "border-ring bg-accent" : "border-transparent",
      )}
      onClick={() => onSelect(item.id)}
    >
      <span className={cn("w-full truncate font-medium", item.title === null && "text-muted-foreground italic")}>
        {item.title ?? "Untitled"}
      </span>
      <span className="flex w-full items-center gap-2 text-xs text-muted-foreground">
        <span className="truncate">{item.profile_name}</span>
        <Badge variant="outline" className={cn("ml-auto px-1 py-0 text-[10px]", state.className)}>
          {state.label}
        </Badge>
      </span>
    </button>
  );
}
