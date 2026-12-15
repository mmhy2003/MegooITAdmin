"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { ActorBadge } from "@/components/audit/actor-badge";
import { EventPanel } from "@/components/audit/event-panel";
import { FilterBar } from "@/components/audit/filter-bar";
import { SavedViewsMenu } from "@/components/audit/views-menu";
import { formatTime } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useOnScreen } from "@/hooks/use-on-screen";
import { ApiError } from "@/lib/api";
import { riskOf } from "@/lib/assistant/risk";
import {
  type AuditEvent,
  type AuditOptions,
  type Story,
  type StorySummary,
  listStories,
  readOptions,
  readStory,
} from "@/lib/audit/api";
import {
  type AuditFilters, type Outcome, addressOf, apiQuery, filterAddressOf, filtersFrom,
} from "@/lib/audit/filters";
import { OUTCOME_LABELS, actorTypeOf, shortId } from "@/lib/audit/format";
import type { Reader } from "@/lib/audit/links";
import { messageFor } from "@/lib/auth/messages";

const PAGE = "50";
const COLUMNS = 10;
/** A Select item cannot hold "", so "every outcome" has its own value. */
const ALL = "__all__";
const PRE = "overflow-x-auto rounded-md border border-line bg-surface-2 p-2 font-mono text-xs whitespace-pre-wrap";

const OUTCOME_STYLES: Record<Outcome, string> = {
  ran: "text-green-ink border-green",
  failed: "text-pink-ink border-pink",
  rejected: "text-pink-ink border-pink",
  expired: "text-muted-foreground border-line",
  waiting: "text-amber-ink border-amber",
};

/** The proposals read for one first page and the pages after it. */
type Loaded = { key: string; items: StorySummary[]; next: string | null; error: string | null };

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

function seqOf(value: string | null): number | null {
  return value !== null && /^\d+$/.test(value) ? Number(value) : null;
}

/** Seconds as "45 s", "2 min 10 s" or "1 h 5 min". */
function formatSeconds(seconds: number): string {
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) {
    const s = seconds % 60;
    return s === 0 ? `${Math.floor(seconds / 60)} min` : `${Math.floor(seconds / 60)} min ${s} s`;
  }
  const min = Math.floor((seconds % 3600) / 60);
  return min === 0 ? `${Math.floor(seconds / 3600)} h` : `${Math.floor(seconds / 3600)} h ${min} min`;
}

function OutcomeBadge({ outcome }: { outcome: string }) {
  const known = Object.hasOwn(OUTCOME_STYLES, outcome) ? (outcome as Outcome) : null;
  return (
    <Badge variant="outline" className={known ? OUTCOME_STYLES[known] : "text-muted-foreground"}>
      {known ? OUTCOME_LABELS[known] : outcome}
    </Badge>
  );
}

function text(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

function json(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

/** Label and value pairs of a step; a value left out is not shown. */
function Fields({ rows }: { rows: [string, ReactNode][] }) {
  const shown = rows.filter(([, value]) => value !== null && value !== undefined && value !== "");
  if (shown.length === 0) return null;
  return (
    <dl className="grid grid-cols-[9rem_1fr] gap-x-3 gap-y-1 text-sm">
      {shown.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

type Execution = { server_id?: unknown; exit_status?: unknown; error?: unknown };

/** Each server an execution ran on, by name when the pickers know it, and how it ended. */
function executionsOf(e: AuditEvent, options: AuditOptions | null): string[] {
  const executions = e.result_detail?.executions;
  if (!Array.isArray(executions)) return [];
  return (executions as Execution[]).map((x) => {
    const id = text(x.server_id) ?? "";
    const server = options?.servers.find((s) => s.id === id)?.name ?? shortId(id);
    const end = typeof x.exit_status === "number" ? `exit ${x.exit_status}` : (text(x.error) ?? "no exit status");
    return `${server}: ${end}`;
  });
}

type Step = { kind: string; title: string; event: AuditEvent; body: ReactNode };

/** The story's events as steps, in order, then what the agent did next. */
function stepsOf(story: Story, options: AuditOptions | null): Step[] {
  const steps: Step[] = story.events.map((e) => {
    switch (e.action) {
      case "approval.requested":
        return {
          kind: "proposed",
          title: "Proposed",
          event: e,
          body: (
            <Fields
              rows={[
                ["Reason", story.reason],
                ["Expected effect", story.expected_effect],
                ["Undo", story.undo],
              ]}
            />
          ),
        };
      case "approval.viewed":
        return { kind: "seen", title: "Seen by", event: e, body: null };
      case "approval.edited": {
        const change = e.change ?? {};
        return {
          kind: "edited",
          title: "Edited",
          event: e,
          body: (
            <div className="grid gap-2 sm:grid-cols-2">
              <pre aria-label="Before" className={PRE}>{json(change.before ?? null)}</pre>
              <pre aria-label="After" className={PRE}>{json(change.after ?? null)}</pre>
            </div>
          ),
        };
      }
      case "approval.granted":
        return { kind: "approved", title: "Approved", event: e, body: <Fields rows={[["Reason", e.reason]]} /> };
      case "approval.rejected":
        return { kind: "rejected", title: "Rejected", event: e, body: <Fields rows={[["Reason", e.reason]]} /> };
      case "tool_call.run":
        return {
          kind: "executed",
          title: "Executed",
          event: e,
          body: (
            <ul className="flex flex-col gap-1 font-mono text-xs">
              {executionsOf(e, options).map((line, i) => (
                <li key={i}>{line}</li>
              ))}
            </ul>
          ),
        };
      case "tool_call.failed":
        return { kind: "failed", title: "Failed", event: e, body: null };
      case "approval.expired":
        return { kind: "expired", title: "Expired", event: e, body: null };
      default:
        return { kind: "other", title: e.action, event: e, body: null };
    }
  });
  if (story.next !== null) {
    steps.push({
      kind: "next",
      title: "What the agent did next",
      event: story.next,
      body: <span className="font-mono text-xs">{story.next.action}</span>,
    });
  }
  return steps;
}

/** One proposal's story, read when its row opens: each step's event opens the side panel. */
function StoryView({
  id,
  options,
  onEvent,
}: {
  id: string;
  options: AuditOptions | null;
  onEvent: (seq: number) => void;
}) {
  const [state, setState] = useState<{ id: string; story: Story | null; error: string | null } | null>(null);

  useEffect(() => {
    let live = true;
    readStory(id).then(
      (story) => live && setState({ id, story, error: null }),
      (e: unknown) => live && setState({ id, story: null, error: detailOf(e) }),
    );
    return () => {
      live = false;
    };
  }, [id]);

  const current = state?.id === id ? state : null;
  if (current === null) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (current.error === "not_found") {
    return <p className="text-sm">This proposal does not exist or you may not see it</p>;
  }
  if (current.error || current.story === null) {
    return <Alert variant="destructive">{messageFor(current.error ?? "error")}</Alert>;
  }
  return (
    <div className="flex flex-col gap-3 py-2">
      <ol aria-label="Story" className="flex flex-col gap-3 border-l border-line pl-4">
        {stepsOf(current.story, options).map((step) => (
          <li key={`${step.kind}-${step.event.seq}`} data-step={step.kind} className="flex flex-col gap-1">
            <button
              type="button"
              aria-label={`Open the ${step.title} event`}
              className="flex flex-wrap items-center gap-2 rounded-md text-left text-sm hover:bg-muted"
              onClick={() => onEvent(step.event.seq)}
            >
              <span className="font-medium">{step.title}</span>
              <ActorBadge type={actorTypeOf(step.event)} />
              <span>{step.event.actor.name}</span>
              <span className="whitespace-nowrap text-muted-foreground">{formatTime(step.event.time)}</span>
            </button>
            {step.body}
          </li>
        ))}
      </ol>
      <Link href={`/approvals?proposal=${encodeURIComponent(id)}`} className="text-sm text-cyan-ink hover:underline">
        Open in Approvals
      </Link>
    </div>
  );
}

function OutcomeSelect({ value, onValue }: { value: Outcome | null; onValue: (value: Outcome | null) => void }) {
  return (
    <Select value={value ?? ALL} onValueChange={(v) => onValue(v === ALL ? null : (v as Outcome))}>
      <SelectTrigger aria-label="Outcome" className="w-36">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>All outcomes</SelectItem>
        {(Object.keys(OUTCOME_LABELS) as Outcome[]).map((outcome) => (
          <SelectItem key={outcome} value={outcome}>
            {OUTCOME_LABELS[outcome]}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/**
 * The Approvals view: one row per proposal of the address's filters, newest first, with more as the list's end comes
 * on screen. A row opens in place (`?proposal=<id>`) into its story, and a step's event opens in the side panel.
 */
export function ApprovalsView({ reader }: { reader: Reader }) {
  const router = useRouter();
  const params = useSearchParams();
  const address = params.toString();
  /** The filters change only with a filter of the address, not with the proposal, event or saved view open. */
  const filterAddress = useMemo(() => filterAddressOf(address), [address]);
  const filters = useMemo(() => filtersFrom(new URLSearchParams(filterAddress)), [filterAddress]);
  const proposal = new URLSearchParams(address).get("proposal") || null;
  const saved = new URLSearchParams(address).get("saved") || null;
  const open = seqOf(new URLSearchParams(address).get("event"));
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [options, setOptions] = useState<AuditOptions | null>(null);
  const [reloads, setReloads] = useState(0);
  /** A new search, or the same one after Refresh: "today" ends at the moment of either, not of a row opening. */
  const { key, query } = useMemo(() => {
    const q = apiQuery(filters, {});
    q.set("limit", PAGE);
    return { key: `${reloads}:${q}`, query: q.toString() };
  }, [filters, reloads]);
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
    listStories(new URLSearchParams(query)).then(
      (page) => live && setLoaded({ key, items: page.items, next: page.next_before, error: null }),
      (e: unknown) => live && setLoaded({ key, items: [], next: null, error: detailOf(e) }),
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
    listStories(new URLSearchParams(query), next).then(
      (page) =>
        setLoaded((l) => (continues(l) ? { ...l, items: [...l.items, ...page.items], next: page.next_before } : l)),
      (e: unknown) => setLoaded((l) => (continues(l) ? { ...l, next: null, error: detailOf(e) } : l)),
    );
  }, [atEnd, next, key, query]);

  function go(nextFilters: AuditFilters, nextProposal: string | null, event: number | null) {
    const target = new URLSearchParams({ view: "approvals" });
    // The saved view stays linked while its filters change, so the menu can show that they differ.
    if (saved !== null) target.set("saved", saved);
    for (const [name, value] of addressOf(nextFilters)) target.set(name, value);
    if (nextProposal !== null) target.set("proposal", nextProposal);
    if (event !== null) target.set("event", String(event));
    router.replace(`/audit?${target}`, { scroll: false });
  }

  function showChain(seq: number) {
    router.replace(`/audit?${new URLSearchParams({ view: "approvals", chain: String(seq) })}`, { scroll: false });
  }

  return (
    <div className="flex flex-col gap-4">
      <FilterBar
        filters={filters}
        options={options}
        fixed={{}}
        onChange={(changed) => go(changed, proposal, open)}
        onRefresh={() => setReloads((n) => n + 1)}
      >
        <OutcomeSelect value={filters.outcome} onValue={(outcome) => go({ ...filters, outcome }, proposal, open)} />
        <SavedViewsMenu view="approvals" filters={filters} />
      </FilterBar>
      {current?.error && <Alert variant="destructive">{messageFor(current.error)}</Alert>}
      {current === null && <p className="text-sm text-muted-foreground">Loading…</p>}
      {current !== null && !current.error && current.items.length === 0 && (
        <p className="text-sm text-muted-foreground">No proposals match these filters</p>
      )}
      {current !== null && current.items.length > 0 && (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Requested</TableHead>
              <TableHead>Agent</TableHead>
              <TableHead>Person</TableHead>
              <TableHead>Servers</TableHead>
              <TableHead>First command</TableHead>
              <TableHead>Steps</TableHead>
              <TableHead>Risk</TableHead>
              <TableHead>Outcome</TableHead>
              <TableHead>Decided by</TableHead>
              <TableHead>Time to decision</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {current.items.flatMap((s) => {
              const risk = s.risk_class === null ? null : riskOf(s.risk_class);
              const expanded = s.id === proposal;
              const row = (
                <TableRow
                  key={s.id}
                  aria-expanded={expanded}
                  className={`cursor-pointer border-l-4 ${risk?.border ?? "border-transparent"}`}
                  onClick={() => go(filters, expanded ? null : s.id, null)}
                >
                  <TableCell className="whitespace-nowrap">{formatTime(s.requested_at)}</TableCell>
                  <TableCell>
                    <span className="flex flex-col">
                      <span>{s.profile ?? "-"}</span>
                      {s.model && <span className="text-xs text-muted-foreground">{s.model}</span>}
                    </span>
                  </TableCell>
                  <TableCell>{s.person?.name ?? "-"}</TableCell>
                  <TableCell>{s.servers.length === 0 ? "-" : s.servers.join(", ")}</TableCell>
                  <TableCell className="max-w-64">
                    <span className="block truncate font-mono text-xs" title={s.first ?? undefined}>
                      {s.first ?? "-"}
                    </span>
                  </TableCell>
                  <TableCell>{s.steps}</TableCell>
                  <TableCell>
                    {risk && (
                      <Badge variant="outline" className={`${risk.text} ${risk.border}`}>
                        {risk.label}
                      </Badge>
                    )}
                  </TableCell>
                  <TableCell>
                    <OutcomeBadge outcome={s.outcome} />
                  </TableCell>
                  <TableCell>{s.decided_by.length === 0 ? "-" : s.decided_by.join(", ")}</TableCell>
                  <TableCell className="whitespace-nowrap">
                    {s.seconds_to_decision === null ? "-" : formatSeconds(s.seconds_to_decision)}
                  </TableCell>
                </TableRow>
              );
              if (!expanded) return [row];
              return [
                row,
                <TableRow key={`${s.id}-story`} className="hover:bg-transparent">
                  <TableCell colSpan={COLUMNS} className="whitespace-normal">
                    <StoryView id={s.id} options={options} onEvent={(seq) => go(filters, s.id, seq)} />
                  </TableCell>
                </TableRow>,
              ];
            })}
          </TableBody>
        </Table>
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
          onClose={() => go(filters, proposal, null)}
          onFilter={(narrowed) => go({ ...filters, ...narrowed }, null, null)}
          onChain={showChain}
        />
      )}
    </div>
  );
}
