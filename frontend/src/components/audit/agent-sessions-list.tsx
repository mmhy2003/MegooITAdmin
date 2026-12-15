"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { formatCost } from "@/components/assistant/conversation";
import { formatTime } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useOnScreen } from "@/hooks/use-on-screen";
import { ApiError } from "@/lib/api";
import { type AgentSessionRow, listAgentSessions } from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";

type Loaded = { rows: AgentSessionRow[]; next: string | null; error: string | null };

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

/** Every person's agent sessions, newest first, more as the list's end comes on screen; a row opens its chat. */
export function AgentSessionsList() {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const next = loaded?.next ?? null;
  /** The cursor of the last page asked for, so the sentinel asks for each page once. */
  const asked = useRef<string | null>(null);
  const { track, onScreen } = useOnScreen();
  const atEnd = onScreen.includes("end");

  useEffect(() => {
    listAgentSessions().then(
      (page) => setLoaded({ rows: page.items, next: page.next_before, error: null }),
      (e: unknown) => setLoaded({ rows: [], next: null, error: detailOf(e) }),
    );
  }, []);

  useEffect(() => {
    if (!atEnd || next === null || asked.current === next) return;
    asked.current = next;
    listAgentSessions(next).then(
      (page) => setLoaded((l) => l && { ...l, rows: [...l.rows, ...page.items], next: page.next_before }),
      (e: unknown) => setLoaded((l) => l && { ...l, next: null, error: detailOf(e) }),
    );
  }, [atEnd, next]);

  if (loaded === null) return <p className="text-sm text-muted-foreground">Loading…</p>;
  return (
    <div className="flex flex-col gap-4">
      {loaded.error && <Alert variant="destructive">{messageFor(loaded.error)}</Alert>}
      {!loaded.error && loaded.rows.length === 0 && (
        <p className="text-sm text-muted-foreground">No agent sessions yet.</p>
      )}
      {loaded.rows.length > 0 && (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Person</TableHead>
              <TableHead>Profile</TableHead>
              <TableHead>Model</TableHead>
              <TableHead>Title</TableHead>
              <TableHead>Started</TableHead>
              <TableHead>Ended</TableHead>
              <TableHead>Tokens</TableHead>
              <TableHead>Cost</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {loaded.rows.map((row) => (
              <TableRow key={row.id}>
                <TableCell>{row.person.name}</TableCell>
                <TableCell>{row.profile}</TableCell>
                <TableCell>{row.model ?? "-"}</TableCell>
                <TableCell>
                  <Link
                    href={`/assistant?session=${encodeURIComponent(row.id)}`}
                    className="underline-offset-4 hover:underline"
                  >
                    {row.title ?? "Untitled"}
                  </Link>
                </TableCell>
                <TableCell className="whitespace-nowrap">{formatTime(row.started_at)}</TableCell>
                <TableCell className="whitespace-nowrap">
                  {row.ended_at === null ? "-" : formatTime(row.ended_at)}
                </TableCell>
                <TableCell>
                  {row.input_tokens}/{row.output_tokens}
                </TableCell>
                <TableCell>{row.cost_microusd === null ? "-" : formatCost(row.cost_microusd)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      {next !== null && (
        <div ref={track("end")} className="py-2 text-center text-sm text-muted-foreground">
          Loading more…
        </div>
      )}
    </div>
  );
}
