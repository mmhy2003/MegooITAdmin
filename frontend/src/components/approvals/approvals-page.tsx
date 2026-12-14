"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useInboxStamp } from "@/components/approvals/approvals-provider";
import { ProposalList } from "@/components/approvals/proposal-list";
import { ProposalPane } from "@/components/approvals/proposal-pane";
import { STATE_LABELS } from "@/components/assistant/approval-card";
import type { Me } from "@/components/profile/profile-page";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useIsMobile } from "@/hooks/use-mobile";
import type { ServerGroup } from "@/lib/access";
import { apiFetch } from "@/lib/api";
import {
  listProposals,
  type ProposalFilters,
  type ProposalPage,
  type ProposalState,
  type ProposalSummary,
} from "@/lib/assistant/api";
import { waitingRows } from "@/lib/inbox/rows";
import { cn } from "@/lib/utils";

type Tab = "waiting" | "history";
type Address = { tab: Tab; group: string | null; state: ProposalState | null; proposal: string | null };

/** The states a decided proposal can be in: the History tab's state filter. */
const DECIDED: ProposalState[] = ["approved", "run", "rejected", "expired", "withdrawn"];
const ALL = "all";
const PAGE_SIZE = 100;
const TAB = "-mb-px border-b-2 px-3 py-2 text-sm font-medium";

/**
 * The list on screen: `filters` names the filters it was read for, so a list of other filters is not shown, and
 * `extended` says that older pages were loaded into it.
 */
type Listing = {
  filters: string;
  items: ProposalSummary[];
  nextBefore: string | null;
  failed: boolean;
  extended: boolean;
};

/** A new first page for `filters`; it keeps the older pages already loaded for the same filters below it. */
function refreshed(was: Listing | null, filters: string, page: ProposalPage): Listing {
  const fresh = { filters, items: page.items, nextBefore: page.next_before, failed: false, extended: false };
  if (was === null || was.filters !== filters || !was.extended || page.next_before === null) return fresh;
  const ids = new Set(page.items.map((item) => item.id));
  const last = page.items.at(-1);
  const cutoff = last === undefined ? Infinity : Date.parse(last.created_at);
  const older = was.items.filter((item) => !ids.has(item.id) && Date.parse(item.created_at) <= cutoff);
  return { ...fresh, items: [...page.items, ...older], nextBefore: was.nextBefore, extended: true };
}

function isDecided(value: string | null): value is ProposalState {
  return DECIDED.includes(value as ProposalState);
}

function readAddress(params: URLSearchParams): Address {
  const tab: Tab = params.get("tab") === "history" ? "history" : "waiting";
  const state = params.get("state");
  return {
    tab,
    group: params.get("group"),
    state: tab === "history" && isDecided(state) ? state : null,
    proposal: params.get("proposal"),
  };
}

function filtersOf(tab: Tab, group: string | null, state: ProposalState | null): ProposalFilters {
  return {
    waiting: tab === "waiting",
    ...(group !== null && { server_group_id: group }),
    ...(state !== null && { state }),
    limit: PAGE_SIZE,
  };
}

/** The clock the waiting rows are read against, a tick a second, so a lapsed row goes by itself. */
function useNow(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/**
 * The Approvals page: the proposals the person may read, waiting or decided, beside the one in the address
 * (`/approvals?tab=&group=&state=&proposal=`). It never picks a proposal by itself.
 */
export function ApprovalsPage() {
  const router = useRouter();
  const params = useSearchParams();
  const address = readAddress(params);
  const { tab, group, state, proposal } = address;
  const stamp = useInboxStamp();
  const isMobile = useIsMobile();
  const now = useNow();
  const [groups, setGroups] = useState<ServerGroup[]>([]);
  const [canOpenAnyChat, setCanOpenAnyChat] = useState(false);
  const [listing, setListing] = useState<Listing | null>(null);
  // The proposal whose first read was checked: only a link to a decided one moves to History, not a decision seen
  // while it is open.
  const checked = useRef<string | null>(null);

  useEffect(() => {
    let live = true;
    apiFetch<Me>("/auth/me").then(
      (me) => live && setCanOpenAnyChat(me.user.platform_role === "owner" || me.user.platform_role === "auditor"),
      () => {},
    );
    apiFetch<ServerGroup[]>("/server-groups").then(
      (found) => live && setGroups(found),
      () => {},
    );
    return () => {
      live = false;
    };
  }, []);

  const filters = JSON.stringify([tab, group, state]);

  // A new stamp reads the list again behind the one on screen; new filters show nothing until their list comes.
  useEffect(() => {
    let live = true;
    listProposals(filtersOf(tab, group, state)).then(
      (page) => live && setListing((was) => refreshed(was, filters, page)),
      () =>
        live &&
        setListing((was) =>
          was !== null && was.filters === filters && !was.failed
            ? was
            : { filters, items: [], nextBefore: null, failed: true, extended: false },
        ),
    );
    return () => {
      live = false;
    };
  }, [filters, stamp, tab, group, state]);

  const current = listing !== null && listing.filters === filters ? listing : null;

  function loadMore() {
    if (current === null || current.nextBefore === null) return;
    const before = current.nextBefore;
    listProposals({ ...filtersOf(tab, group, state), before }).then(
      (page) =>
        setListing((was) =>
          was !== null && was.filters === filters && was.nextBefore === before
            ? { ...was, items: [...was.items, ...page.items], nextBefore: page.next_before, extended: true }
            : was,
        ),
      () => {},
    );
  }

  function go(change: Partial<Address>) {
    if (change.proposal !== undefined) checked.current = null;
    const next = { ...address, ...change };
    const query = new URLSearchParams(params);
    for (const name of ["tab", "group", "state", "proposal"] as const) {
      const value = name === "tab" ? (next.tab === "history" ? "history" : null) : next[name];
      if (value === null) query.delete(name);
      else query.set(name, value);
    }
    const text = query.toString();
    router.replace(text === "" ? "/approvals" : `/approvals?${text}`);
  }

  const items = current === null ? [] : tab === "waiting" ? waitingRows(current.items, now) : current.items;
  const emptyText =
    current === null
      ? ""
      : current.failed
        ? "The proposals could not be read. Try again later."
        : group !== null || state !== null
          ? "No proposals match these filters."
          : tab === "waiting"
            ? "Nothing waits for a decision."
            : "No decided proposals yet.";

  const list = (
    <div className="flex min-h-0 flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Select value={group ?? ALL} onValueChange={(id) => go({ group: id === ALL ? null : id })}>
          <SelectTrigger aria-label="Group" className="w-40">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All groups</SelectItem>
            {groups.map((g) => (
              <SelectItem key={g.id} value={g.id}>
                {g.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {tab === "history" && (
          <Select value={state ?? ALL} onValueChange={(s) => go({ state: isDecided(s) ? s : null })}>
            <SelectTrigger aria-label="State" className="w-36">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All states</SelectItem>
              {DECIDED.map((s) => (
                <SelectItem key={s} value={s}>
                  {STATE_LABELS[s]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      </div>
      <ProposalList
        items={items}
        selectedId={proposal}
        now={now}
        onSelect={(id) => go({ proposal: id })}
        emptyText={emptyText}
        onLoadMore={current?.nextBefore != null ? loadMore : undefined}
      />
    </div>
  );

  const pane =
    proposal !== null ? (
      <ProposalPane
        id={proposal}
        stamp={stamp}
        canOpenAnyChat={canOpenAnyChat}
        onBack={isMobile ? () => go({ proposal: null }) : undefined}
        onLoaded={(p) => {
          if (checked.current === p.id) return;
          checked.current = p.id;
          if (p.state !== "waiting" && tab !== "history") go({ tab: "history", state: null });
        }}
      />
    ) : (
      <p className="p-2 text-sm text-muted-foreground">Pick a proposal to see it.</p>
    );

  return (
    <div className="flex flex-col gap-4">
      <div role="tablist" aria-label="Approvals" className="flex gap-1 border-b">
        {(["waiting", "history"] as const).map((t) => (
          <button
            key={t}
            type="button"
            role="tab"
            aria-selected={tab === t}
            className={cn(
              TAB,
              tab === t ? "border-ring text-foreground" : "border-transparent text-muted-foreground",
            )}
            // A tab of its own: the state filter and the selection stay behind.
            onClick={() => tab !== t && go({ tab: t, state: null, proposal: null })}
          >
            {t === "waiting" ? "Waiting" : "History"}
          </button>
        ))}
      </div>
      {isMobile ? (
        proposal !== null ? (
          pane
        ) : (
          list
        )
      ) : (
        <div className="grid gap-4 md:grid-cols-[22rem_1fr]">
          {list}
          {pane}
        </div>
      )}
    </div>
  );
}
