"use client";

import {
  useCallback, useEffect, useMemo, useState, useSyncExternalStore, type KeyboardEvent, type ReactNode,
} from "react";
import { LogPane } from "@/components/logs/log-pane";
import { LogToolbar } from "@/components/logs/log-toolbar";
import { SourceDialog } from "@/components/logs/source-dialog";
import { useFiltered } from "@/components/logs/use-filtered";
import { AllowlistDialog } from "@/components/settings/allowlist-dialog";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { LogFeed } from "@/lib/logs/feed";
import { Merger } from "@/lib/logs/merge";
import { encodeSource, sourceLabel, type LogSource, type ViewState } from "@/lib/logs/sources";
import type { Row } from "@/lib/logs/store";
import type { Server } from "@/lib/servers";

/** The tag colours of a merged pane: `log-tag-0` to `log-tag-5`, by the source's index. */
const TONES = 6;
/** The title of a source whose server is not among those the person sees. */
const UNKNOWN_SERVER = "Unknown server";
const NONE: string[] = [];

/** The selected rows of one pane: `pane` is the source's id, or "merged"; a shift-click extends from `anchor`. */
type Selection = { pane: string; anchor: string; keys: string[] };

/** A click on the row `key` of `pane`: it selects that row, or with `extend` the rows from the anchor to it. */
function select(current: Selection | null, pane: string, rows: Row[], key: string, extend: boolean): Selection {
  const from = extend && current?.pane === pane ? rows.findIndex((r) => r.key === current.anchor) : -1;
  const to = rows.findIndex((r) => r.key === key);
  if (from < 0 || to < 0) return { pane, anchor: key, keys: [key] };
  const between = rows.slice(Math.min(from, to), Math.max(from, to) + 1);
  const keys = between.filter((r) => r.kind === "line").map((r) => r.key);
  return { pane, anchor: current!.anchor, keys };
}

/** The state and `onChange` of the latest render, for the viewer's own feed to say a swapped container through. */
class Latest {
  constructor(public state: ViewState, public onChange: (next: ViewState) => void) {}

  set(state: ViewState, onChange: (next: ViewState) => void): void {
    this.state = state;
    this.onChange = onChange;
  }

  swapped(sources: LogSource[]): void {
    this.onChange({ ...this.state, sources });
  }
}

/**
 * The live log viewer: a log feed for the sources of `state`, shown side by side or merged, under the toolbar of its
 * settings. Every change of sources or settings goes out through `onChange`, including a recreated container found
 * again by its name, which its own feed says before the sources are subscribed to.
 */
export function LogViewer({ state, onChange, servers, serverId, extra, feed: given }: {
  state: ViewState;
  onChange: (next: ViewState) => void;
  servers: Server[];
  /** The one server the source dialog adds for, as on a server's Logs tab. */
  serverId?: string;
  extra?: ReactNode;
  /** A log tab's feed: the viewer only draws it, and never connects or closes it. */
  feed?: LogFeed;
}) {
  // Without a given feed the viewer keeps its own, which says a swapped container through the latest `onChange`. It
  // outlives a remount (React's strict mode mounts twice); each mount connects it and disconnects it again.
  const [{ own, latest }] = useState(() => {
    const latest = new Latest(state, onChange);
    return { own: new LogFeed({ onSwapped: (sources) => latest.swapped(sources) }), latest };
  });
  useEffect(() => {
    latest.set(state, onChange);
  }, [latest, state, onChange]);
  useEffect(() => {
    if (given) return;
    own.connect();
    return () => own.disconnect();
  }, [own, given]);
  const feed = given ?? own;
  const { store } = feed;
  const subscribe = useCallback((listener: () => void) => store.subscribe(listener), [store]);
  const read = useCallback(() => store.snapshot(), [store]);
  const [merger] = useState(() => new Merger());
  const snapshot = useSyncExternalStore(subscribe, read, read);
  const [adding, setAdding] = useState(false);
  // Whether the person manages each group's log file patterns, read once per group for a file it refused.
  const [manages, setManages] = useState<ReadonlyMap<string, boolean>>(new Map());
  const [asked] = useState(() => new Set<string>());
  const [managing, setManaging] = useState<{ id: string; name: string } | null>(null);
  const [selection, setSelection] = useState<Selection | null>(null);

  // Runs when the sources change, not on every new array of the same sources (a settings change).
  const sourcesKey = state.sources.map(encodeSource).join(" ");
  useEffect(() => {
    feed.setSources(latest.state.sources);
  }, [sourcesKey, feed, latest]);

  const { settings } = state;
  const merged = settings.layout === "merged";
  const { entries } = snapshot;
  const byId = useMemo(() => new Map(servers.map((s) => [s.id, s])), [servers]);
  const serverName = (id: string) => byId.get(id)?.name ?? UNKNOWN_SERVER;
  const groupOf = (id: string) => byId.get(id);

  // The groups of the files refused for matching none of their patterns.
  const refusedGroups = [...new Set(entries.flatMap((e) => {
    const group = e.state.state === "denied" && e.state.reason === "not_allowed" && groupOf(e.source.server_id);
    return group ? [group.group_id] : [];
  }))].join(" ");
  useEffect(() => {
    for (const group of refusedGroups ? refusedGroups.split(" ") : []) {
      if (asked.has(group)) continue;
      asked.add(group);
      apiFetch<{ can_manage: boolean }>(`/server-groups/${group}/log-allowlist`).then(
        (list) => setManages((known) => new Map(known).set(group, list.can_manage)),
        () => asked.delete(group),
      );
    }
  }, [refusedGroups, asked]);
  const serverOf = (sourceId: string) => {
    const entry = entries.find((e) => e.id === sourceId);
    return entry && groupOf(entry.source.server_id);
  };
  const sourceServer = (sourceId: string) => {
    const id = entries.find((e) => e.id === sourceId)?.source.server_id ?? "";
    return { id, name: serverName(id) };
  };
  const managesPatterns = (sourceId: string) => {
    const server = serverOf(sourceId);
    return server !== undefined && manages.get(server.group_id) === true;
  };
  const managePatterns = (sourceId: string) => {
    const server = serverOf(sourceId);
    if (server) setManaging({ id: server.group_id, name: server.group_name });
  };
  // A merged pane's label and coloured tag of each source: its server and what it follows.
  const tagged = useMemo(() => {
    const labels = new Map<string, string>();
    const tags = new Map<string, { text: string; tone: number }>();
    entries.forEach((e, i) => {
      const text = `${byId.get(e.source.server_id)?.name ?? UNKNOWN_SERVER} · ${sourceLabel(e.source)}`;
      labels.set(e.id, text);
      tags.set(e.id, { text, tone: i % TONES });
    });
    return { labels, tags };
  }, [entries, byId]);
  const lists = useMemo(
    () => (merged ? [merger.update(entries)] : entries.map((e) => e.rows)),
    [merged, merger, entries],
  );
  const filtered = useFiltered(lists, settings);

  function remove(id: string) {
    onChange({ ...state, sources: state.sources.filter((s) => encodeSource(s) !== id) });
  }

  const active = () => feed.active();
  const clearSelection = () => setSelection(null);
  const pane = {
    socket: snapshot.socket,
    utc: settings.utc,
    wrap: settings.wrap,
    filter: filtered.filter,
    onRetryNow: (id: string) => store.retryNow(id),
    onReconnect: (id: string) => feed.reconnect(id),
    onClearSelection: clearSelection,
    serverOf: sourceServer,
  };
  /** The selection props of the pane `id`, whose rows are `rows`. */
  const selectable = (id: string, rows: Row[]) => ({
    selectedKeys: selection?.pane === id ? selection.keys : NONE,
    onSelect: (key: string, extend: boolean) => setSelection((current) => select(current, id, rows, key, extend)),
  });

  function onKeyDown(e: KeyboardEvent) {
    active();
    // A dialog's Escape reaches here through its portal: it closes the dialog, and leaves the selection.
    if (e.key === "Escape" && e.currentTarget.contains(e.target as Node)) clearSelection();
  }

  return (
    <div className="flex flex-col gap-4" onPointerDown={active} onKeyDown={onKeyDown} onWheel={active}
      onScrollCapture={active}>
      <LogToolbar settings={settings} onSettings={(next) => onChange({ ...state, settings: next })}
        matched={filtered.matched} total={filtered.total} onAddSource={() => setAdding(true)} extra={extra} />
      {snapshot.idle && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-sm">
          <p className="min-w-0 flex-1">Paused after 30 minutes without activity.</p>
          <Button size="sm" variant="outline" onClick={() => store.resume()}>Resume</Button>
        </div>
      )}
      {merged ? (
        // No remove button: a merged pane has no one source to remove. Side by side, each pane has its own.
        entries.length > 0 && (
          <LogPane {...pane} {...selectable("merged", filtered.lists[0] ?? [])} title="Merged" entry={null}
            entries={entries} rows={filtered.lists[0] ?? []} merged={tagged} onManagePatterns={managePatterns}
            managesPatterns={managesPatterns} downloadParts={["merged"]} />
        )
      ) : (
        // The columns follow the viewer's own width, so it stacks in a narrow pane of the Sessions page.
        <div className="@container">
          <div className="grid gap-4 @3xl:grid-cols-2 @7xl:grid-cols-3">
            {entries.map((entry, i) => {
              const title = serverName(entry.source.server_id);
              const rows = filtered.lists[i] ?? [];
              return (
                <LogPane key={entry.id} {...pane} {...selectable(entry.id, rows)} title={title} entry={entry}
                  entries={[entry]} rows={rows} merged={null} onRemove={remove}
                  onManagePatterns={managesPatterns(entry.id) ? managePatterns : undefined}
                  downloadParts={[title, sourceLabel(entry.source)]} />
              );
            })}
          </div>
        </div>
      )}
      <SourceDialog open={adding} onOpenChange={setAdding} servers={servers} serverId={serverId}
        current={state.sources} onAdd={(added) => onChange({ ...state, sources: [...state.sources, ...added] })} />
      <AllowlistDialog group={managing} open={managing !== null} onOpenChange={(open) => !open && setManaging(null)} />
    </div>
  );
}
