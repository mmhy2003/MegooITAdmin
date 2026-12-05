"use client";

import { RefreshCw, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { unitLogsHref } from "@/components/servers/services/unit-menu";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { formatBytes } from "@/lib/metrics";
import { formatStarted } from "@/lib/processes/format";
import type { Server } from "@/lib/servers";
import { UNIT_VERB_TEXTS, UNIT_VERBS, unitVerbsAllowed, type UnitVerb } from "@/lib/units/actions";
import { readUnitLines, type LogLine, type Unit } from "@/lib/units/listing";
import { listingText } from "@/lib/workloads";

const DASH = "—";

/** One read of the last log lines: the lines, or why there are none. `key` tells which unit and which read it was. */
type LinesRead = { key: string; lines: LogLine[] } | { key: string; failed: string };

function Field({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{title}</dt>
      <dd className="truncate">{children}</dd>
    </div>
  );
}

function stateText(unit: Unit): string {
  return unit.sub === "" || unit.sub === unit.state ? unit.state : `${unit.state} (${unit.sub})`;
}

/** The unit's last log lines, read when the panel opens for it and again on Refresh. */
function LastLines({ serverId, unit }: { serverId: string; unit: string }) {
  const [attempt, setAttempt] = useState(0);
  const [read, setRead] = useState<LinesRead | null>(null);
  const key = `${unit}\n${attempt}`;

  useEffect(() => {
    let live = true;
    readUnitLines(serverId, unit).then(
      (answer) => {
        if (!live) return;
        setRead(
          answer.status === "ok" ? { key, lines: answer.lines } : { key, failed: listingText(answer.status, "units") },
        );
      },
      (e: unknown) => {
        if (live) setRead({ key, failed: messageFor(e instanceof ApiError ? e.detail : "error") });
      },
    );
    return () => {
      live = false;
    };
  }, [serverId, unit, key]);

  const current = read?.key === key ? read : null;
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-xs font-medium text-muted-foreground">Last log lines</h4>
        <Button variant="outline" size="sm" onClick={() => setAttempt((n) => n + 1)}>
          <RefreshCw aria-hidden />
          Refresh
        </Button>
      </div>
      {current === null ? (
        <p className="text-muted-foreground">Reading…</p>
      ) : "failed" in current ? (
        <p className="text-destructive">{current.failed}</p>
      ) : current.lines.length === 0 ? (
        <p className="text-muted-foreground">No log lines.</p>
      ) : (
        <ol aria-label="Last log lines" className="flex flex-col gap-1 font-mono text-xs">
          {current.lines.map((line, i) => (
            <li key={i} className="break-words">
              <span className="text-muted-foreground">{formatStarted(line.time)}</span>
              {line.priority !== null && <span className="ml-2 uppercase">{line.priority}</span>}
              <span className="ml-2 whitespace-pre-wrap">{line.text}</span>
            </li>
          ))}
        </ol>
      )}
      <Link href={unitLogsHref(serverId, unit)} className="self-start text-primary underline-offset-4 hover:underline">
        Open in Logs
      </Link>
    </section>
  );
}

/**
 * One unit of the table in full: its values and description, the verbs with Manage services and containers, and its
 * last log lines with View logs. A unit that is no longer listed keeps the last values it had.
 */
export function UnitDetails({ server, unit, gone, canManage, onVerb, onClose }: {
  server: Server;
  unit: Unit;
  /** The unit is gone from the listing; `unit` is what it last said. */
  gone: boolean;
  canManage: boolean;
  onVerb: (verb: UnitVerb) => void;
  onClose: () => void;
}) {
  const allowed = unitVerbsAllowed(unit);
  return (
    <aside aria-label="Unit details" className="flex min-w-0 flex-col gap-4 rounded-md border p-4 text-sm">
      <div className="flex items-start justify-between gap-2">
        <h3 className="min-w-0 font-mono font-semibold break-words">{unit.unit}</h3>
        <Button variant="ghost" size="icon-sm" aria-label="Close details" onClick={onClose}>
          <X aria-hidden />
        </Button>
      </div>
      {gone && <p className="text-muted-foreground">This unit is no longer listed.</p>}
      {unit.description !== "" && <p>{unit.description}</p>}
      {canManage && (
        <div role="group" aria-label="Actions" className="flex flex-wrap gap-2">
          {UNIT_VERBS.map((verb) => (
            <Button
              key={verb}
              variant={UNIT_VERB_TEXTS[verb].destructive ? "destructive" : "outline"}
              size="sm"
              disabled={!allowed[verb]}
              onClick={() => onVerb(verb)}
            >
              {UNIT_VERB_TEXTS[verb].button}
            </Button>
          ))}
        </div>
      )}
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2">
        <Field title="State">{stateText(unit)}</Field>
        <Field title="Starts at boot">{unit.enabled || DASH}</Field>
        <Field title="Memory">{formatBytes(unit.memory_bytes)}</Field>
        <Field title="Since">{unit.since === null ? DASH : formatStarted(unit.since)}</Field>
        <Field title="Main PID">
          <span className="font-mono tabular-nums">{unit.main_pid ?? DASH}</span>
        </Field>
      </dl>
      <div className="border-t pt-3">
        {server.can_view_logs ? (
          <LastLines serverId={server.id} unit={unit.unit} />
        ) : (
          <p className="text-muted-foreground">You need View logs in {server.group_name} to see log lines.</p>
        )}
      </div>
    </aside>
  );
}
