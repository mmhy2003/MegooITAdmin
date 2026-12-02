"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { EndSessionDialog } from "@/components/audit/end-session-dialog";
import { formatTime } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useRefresh } from "@/hooks/use-refresh";
import type { PlatformRole } from "@/lib/access";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import {
  auditSessionHref,
  endReasonLabel,
  listSessions,
  PROTOCOL_LABELS,
  RECORDING_STATE_TEXTS,
  type RemoteSession,
  type SessionFilters,
  type SessionList,
} from "@/lib/remote-sessions";
import { countdown } from "@/lib/terminal/policy";

/** How often the list is read again, so live sessions appear and end without a reload. */
const REFRESH_EVERY_MS = 10_000;

/** A Select item cannot hold "", so "everything" has its own value. */
const ALL = "all";

/** The filters as the page holds them: `since` is the date input's local day, not yet an instant. */
type Chosen = {
  type: "terminal" | "desktop" | null;
  state: "live" | "ended" | null;
  person: string | null;
  server: string | null;
  since: string;
};

const NO_FILTERS: Chosen = { type: null, state: null, person: null, server: null, since: "" };

function filtersOf(chosen: Chosen): SessionFilters {
  return {
    state: chosen.state ?? undefined,
    person: chosen.person ?? undefined,
    server: chosen.server ?? undefined,
    // The start of the chosen day where the person is.
    since: chosen.since === "" ? undefined : new Date(`${chosen.since}T00:00`).toISOString(),
    type: chosen.type ?? undefined,
  };
}

/** Keeps the first row of each session, in case new sessions shifted one onto the next page meanwhile. */
function joined(pages: SessionList[]): SessionList {
  const seen = new Set<string>();
  const items = pages.flatMap((p) => p.items).filter((row) => !seen.has(row.id) && seen.add(row.id));
  const last = pages[pages.length - 1];
  return { items, has_more: last.has_more, people: last.people, servers: last.servers };
}

function durationOf(row: RemoteSession): string {
  if (row.ended_at === null) return "Live";
  return countdown((Date.parse(row.ended_at) - Date.parse(row.started_at)) / 1000);
}

/** Audit → Sessions: every terminal and desktop session, newest first; the Owner watches or ends the live ones. */
export function SessionsList({ role }: { role: PlatformRole }) {
  const [chosen, setChosen] = useState<Chosen>(NO_FILTERS);
  const [list, setList] = useState<SessionList | null>(null);
  const [pages, setPages] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [ending, setEnding] = useState<RemoteSession | null>(null);
  // Each foreground read takes a number; an answer is applied only while its read is still the latest.
  const reads = useRef(0);
  const filters = useMemo(() => filtersOf(chosen), [chosen]);

  const reload = useCallback(() => {
    const read = ++reads.current;
    return listSessions(filters).then(
      (first) => {
        if (read !== reads.current) return;
        setList(first);
        setPages(1);
        setError(null);
      },
      (e: unknown) => {
        if (read === reads.current) setError(e instanceof ApiError ? e.detail : "error");
      },
    );
  }, [filters]);

  useEffect(() => {
    void reload();
  }, [reload]);

  // A background re-read covers every page shown, applies only if no foreground read started meanwhile, and fails
  // silently.
  const refresh = useCallback(() => {
    const read = reads.current;
    Promise.all(Array.from({ length: pages }, (_, i) => listSessions(filters, i + 1, true))).then(
      (answers) => {
        if (read === reads.current) setList(joined(answers));
      },
      () => {},
    );
  }, [filters, pages]);
  useRefresh(refresh, ending === null, REFRESH_EVERY_MS);

  function more() {
    const read = ++reads.current;
    const next = pages + 1;
    listSessions(filters, next).then(
      (answer) => {
        if (read !== reads.current) return;
        setList((shown) => shown && joined([shown, answer]));
        setPages(next);
        setError(null);
      },
      (e: unknown) => {
        if (read === reads.current) setError(e instanceof ApiError ? e.detail : "error");
      },
    );
  }

  function ended() {
    setEnding(null);
    void reload();
  }

  const owner = role === "owner";
  const filtered =
    chosen.type !== null ||
    chosen.state !== null ||
    chosen.person !== null ||
    chosen.server !== null ||
    chosen.since !== "";

  return (
    <div className="space-y-4">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      <div className="flex flex-wrap items-end gap-2">
        <Select
          value={chosen.type ?? ALL}
          onValueChange={(v) => setChosen({ ...chosen, type: v === ALL ? null : (v as "terminal" | "desktop") })}
        >
          <SelectTrigger aria-label="Type" className="w-36">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All</SelectItem>
            <SelectItem value="terminal">Terminals</SelectItem>
            <SelectItem value="desktop">Desktops</SelectItem>
          </SelectContent>
        </Select>
        <Select
          value={chosen.state ?? ALL}
          onValueChange={(v) => setChosen({ ...chosen, state: v === ALL ? null : (v as "live" | "ended") })}
        >
          <SelectTrigger aria-label="State" className="w-32">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All</SelectItem>
            <SelectItem value="live">Live</SelectItem>
            <SelectItem value="ended">Ended</SelectItem>
          </SelectContent>
        </Select>
        <Select
          value={chosen.person ?? ALL}
          onValueChange={(v) => setChosen({ ...chosen, person: v === ALL ? null : v })}
        >
          <SelectTrigger aria-label="Person" className="w-48">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>Everyone</SelectItem>
            {list?.people.map((p) => (
              <SelectItem key={p.id} value={p.id}>
                {p.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          value={chosen.server ?? ALL}
          onValueChange={(v) => setChosen({ ...chosen, server: v === ALL ? null : v })}
        >
          <SelectTrigger aria-label="Server" className="w-48">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All servers</SelectItem>
            {list?.servers.map((name) => (
              <SelectItem key={name} value={name}>
                {name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <div className="flex items-center gap-2">
          <Label htmlFor="sessions-since">Since</Label>
          <Input
            id="sessions-since"
            type="date"
            className="w-40"
            value={chosen.since}
            onChange={(e) => setChosen({ ...chosen, since: e.target.value })}
          />
        </div>
      </div>
      {list &&
        (list.items.length === 0 ? (
          <p className="text-muted-foreground">{filtered ? "No session matches these filters." : "No sessions yet."}</p>
        ) : (
          <>
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Person</TableHead>
                    <TableHead>Server</TableHead>
                    <TableHead>Type</TableHead>
                    <TableHead>Account</TableHead>
                    <TableHead>Started</TableHead>
                    <TableHead>Duration</TableHead>
                    <TableHead>Ended</TableHead>
                    <TableHead>Recording</TableHead>
                    {owner && (
                      <TableHead>
                        <span className="sr-only">Actions</span>
                      </TableHead>
                    )}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {list.items.map((row) => {
                    const href = auditSessionHref(row.id);
                    const live = row.ended_at === null;
                    return (
                      <TableRow key={row.id}>
                        <TableCell>
                          <Link href={href} className="font-medium hover:underline">
                            {row.user_name}
                          </Link>
                        </TableCell>
                        <TableCell>{row.server_name}</TableCell>
                        <TableCell>
                          <Badge variant="outline">{PROTOCOL_LABELS[row.protocol]}</Badge>
                        </TableCell>
                        <TableCell className="font-mono">{row.account}</TableCell>
                        <TableCell>{formatTime(row.started_at)}</TableCell>
                        <TableCell>{live ? <Badge>Live</Badge> : durationOf(row)}</TableCell>
                        <TableCell>{endReasonLabel(row.end_reason)}</TableCell>
                        <TableCell>{RECORDING_STATE_TEXTS[row.recording_state]}</TableCell>
                        {owner && (
                          <TableCell className="text-right">
                            {live && (
                              <div className="flex justify-end gap-2">
                                <Button asChild size="sm" variant="outline">
                                  <Link href={href}>Watch</Link>
                                </Button>
                                <Button size="sm" variant="destructive" onClick={() => setEnding(row)}>
                                  End
                                </Button>
                              </div>
                            )}
                          </TableCell>
                        )}
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
            {list.has_more && (
              <Button variant="outline" onClick={more}>
                More
              </Button>
            )}
          </>
        ))}
      {owner && (
        <EndSessionDialog
          session={ending}
          open={ending !== null}
          onOpenChange={(open) => !open && setEnding(null)}
          onEnded={ended}
        />
      )}
    </div>
  );
}
