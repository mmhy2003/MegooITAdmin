"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { EventPanel } from "@/components/audit/event-panel";
import { ExportMenu } from "@/components/audit/export-menu";
import { type ExtraColumn, EventRows } from "@/components/audit/event-rows";
import { FilterBar } from "@/components/audit/filter-bar";
import { SavedViewsMenu } from "@/components/audit/views-menu";
import { Alert } from "@/components/ui/alert";
import { useOnScreen } from "@/hooks/use-on-screen";
import { ApiError } from "@/lib/api";
import { type AuditEvent, type AuditOptions, type SavableView, listEvents, readOptions } from "@/lib/audit/api";
import { type AuditFilters, addressOf, apiQuery, filterAddressOf, filtersFrom } from "@/lib/audit/filters";
import type { Reader } from "@/lib/audit/links";
import { messageFor } from "@/lib/auth/messages";

const PAGE = "50";
/** The views of the Audit page this component shows, each with its saved views. */
const SAVABLE: readonly SavableView[] = ["timeline", "human", "ai"];

/** The events read for one first page and the pages after it. */
type Loaded = { key: string; events: AuditEvent[]; next: string | null; error: string | null };

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

function seqOf(value: string | null): number | null {
  return value !== null && /^\d+$/.test(value) ? Number(value) : null;
}

/**
 * The events of the address's filters, newest first: a filter bar, the rows, more rows as the list's end comes on
 * screen, and the open event (`?event=<seq>`) in a side panel. `fixed` filters are always applied and not shown, so
 * the Timeline, Human and AI activity and the Audit tabs are all this one component under their own `basePath`.
 */
export function EventTimeline({
  basePath,
  baseQuery,
  fixed = {},
  reader,
  extraColumn,
}: {
  basePath: string;
  baseQuery: Record<string, string>;
  fixed?: Partial<AuditFilters>;
  reader: Reader;
  extraColumn?: ExtraColumn;
}) {
  const router = useRouter();
  const params = useSearchParams();
  const address = params.toString();
  /** The filters change only with a filter of the address, not with the event, saved view or proposal open. */
  const filterAddress = useMemo(() => filterAddressOf(address), [address]);
  const filters = useMemo(() => filtersFrom(new URLSearchParams(filterAddress)), [filterAddress]);
  const open = seqOf(new URLSearchParams(address).get("event"));
  /** Saved views belong to the Audit page, not to an Audit tab elsewhere. */
  const savable = basePath === "/audit" ? (SAVABLE.find((v) => v === baseQuery.view) ?? null) : null;
  const saved = savable !== null ? new URLSearchParams(address).get("saved") || null : null;
  const fixedKey = JSON.stringify(fixed);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [options, setOptions] = useState<AuditOptions | null>(null);
  const [reloads, setReloads] = useState(0);
  /**
   * The first page this render wants: a new search, or the same one after Refresh. "Today" ends at the moment of
   * either, so opening an event neither moves it nor drops the pages read since.
   */
  const { key, query } = useMemo(() => {
    const q = apiQuery(filters, JSON.parse(fixedKey) as Partial<AuditFilters>);
    q.set("limit", PAGE);
    return { key: `${reloads}:${q}`, query: q.toString() };
  }, [filters, fixedKey, reloads]);
  const current = loaded?.key === key ? loaded : null;
  const next = current?.next ?? null;
  /** The key and cursor of the last page asked for, so the sentinel asks for each page once. */
  const asked = useRef<string | null>(null);
  const { track, onScreen } = useOnScreen();
  const atEnd = onScreen.includes("end");

  useEffect(() => {
    readOptions().then(setOptions, () => setOptions(null));
  }, []);

  useEffect(() => {
    let live = true;
    listEvents(new URLSearchParams(query)).then(
      (page) => live && setLoaded({ key, events: page.items, next: page.next_before, error: null }),
      (e: unknown) => live && setLoaded({ key, events: [], next: null, error: detailOf(e) }),
    );
    return () => {
      live = false;
    };
  }, [key, query]);

  useEffect(() => {
    if (!atEnd || next === null || asked.current === `${key}|${next}`) return;
    asked.current = `${key}|${next}`;
    /** A later page joins only the list it continues: not one a new search or Refresh has replaced. */
    const continues = (l: Loaded | null): l is Loaded => l?.key === key && l.next === next;
    listEvents(new URLSearchParams(query), next).then(
      (page) =>
        setLoaded((l) => (continues(l) ? { ...l, events: [...l.events, ...page.items], next: page.next_before } : l)),
      (e: unknown) => setLoaded((l) => (continues(l) ? { ...l, next: null, error: detailOf(e) } : l)),
    );
  }, [atEnd, next, key, query]);

  function go(nextFilters: AuditFilters, event: number | null) {
    const target = new URLSearchParams(baseQuery);
    // The saved view stays linked while its filters change, so the menu can show that they differ.
    if (saved !== null) target.set("saved", saved);
    for (const [key, value] of addressOf(nextFilters)) target.set(key, value);
    if (event !== null) target.set("event", String(event));
    router.replace(`${basePath}?${target}`, { scroll: false });
  }

  /** The chain replaces the view on the Audit page; an Audit tab elsewhere opens it there. */
  function showChain(seq: number) {
    if (basePath !== "/audit") {
      router.push(`/audit?chain=${seq}`);
      return;
    }
    const target = new URLSearchParams(baseQuery);
    target.set("chain", String(seq));
    router.replace(`/audit?${target}`, { scroll: false });
  }

  return (
    <div className="flex flex-col gap-4">
      <FilterBar
        filters={filters}
        options={options}
        fixed={fixed}
        onChange={(changed) => go(changed, open)}
        onRefresh={() => setReloads((n) => n + 1)}
      >
        {savable !== null && <SavedViewsMenu view={savable} filters={filters} />}
        {reader.role !== null && (
          <ExportMenu query={() => apiQuery(filters, JSON.parse(fixedKey) as Partial<AuditFilters>)} />
        )}
      </FilterBar>
      {current?.error && <Alert variant="destructive">{messageFor(current.error)}</Alert>}
      {current === null && <p className="text-sm text-muted-foreground">Loading…</p>}
      {current !== null && !current.error && current.events.length === 0 && (
        <p className="text-sm text-muted-foreground">No events match these filters</p>
      )}
      {current !== null && current.events.length > 0 && (
        <EventRows
          events={current.events}
          selected={open}
          onOpen={(seq) => go(filters, seq)}
          onPerson={(person) => go({ ...filters, person }, open)}
          extraColumn={extraColumn}
        />
      )}
      {next !== null && (
        <div ref={track("end")} className="py-2 text-center text-sm text-muted-foreground">
          Loading more…
        </div>
      )}
      {open !== null && (
        <EventPanel
          key={open}
          seq={open}
          reader={reader}
          onClose={() => go(filters, null)}
          onFilter={(narrowed) => go({ ...filters, ...narrowed }, null)}
          onChain={showChain}
        />
      )}
    </div>
  );
}
