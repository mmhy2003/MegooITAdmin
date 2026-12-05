"use client";

import { ChevronDown, RefreshCw, X } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { messageFor } from "@/lib/auth/messages";
import { ACTIONS, type Action } from "@/lib/processes/actions";
import { formatCpu, formatRss, formatStarted, labelText, PROTECTION_TEXT, stateText } from "@/lib/processes/format";
import type { ProcessRow } from "@/lib/processes/socket";
import type { DetailsState } from "@/lib/processes/store";
import { keyOf, parentChain } from "@/lib/processes/view";

const SETUP_AGAIN = "Run the setup script on this server again to use actions and to see open ports and open files.";
const ENDED = "This process has ended.";

function Field({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{title}</dt>
      <dd className="truncate">{children}</dd>
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-1">
      <h4 className="text-xs font-medium text-muted-foreground">{title}</h4>
      {children}
    </section>
  );
}

/** The actions on the process: End and Kill, and the other signals and a new priority under More. */
function Actions({ blocked, onAction }: { blocked: string | null; onAction: (action: Action) => void }) {
  const title = blocked ?? undefined;
  const disabled = blocked !== null;
  return (
    <div role="group" aria-label="Actions" className="flex flex-wrap gap-2">
      <Button variant="outline" size="sm" title={title} disabled={disabled} onClick={() => onAction("TERM")}>
        {ACTIONS.TERM.button}
      </Button>
      <Button variant="outline" size="sm" title={title} disabled={disabled} onClick={() => onAction("KILL")}>
        {ACTIONS.KILL.button}
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="outline" size="sm" aria-label="More actions" title={title} disabled={disabled}>
            More
            <ChevronDown aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          {(["HUP", "STOP", "CONT", "priority"] as const).map((action) => (
            <DropdownMenuItem key={action} onSelect={() => onAction(action)}>
              {ACTIONS[action].button}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

/** Open ports and open files, as far as megoo-ctl and the last answer tell; an ended process keeps a read answer. */
function Reads({ ctl, details, ended }: { ctl: number | null; details: DetailsState | undefined; ended: boolean }) {
  if (ctl === null || ctl < 2) return <p className="text-sm text-muted-foreground">{SETUP_AGAIN}</p>;
  if (ended && details?.state !== "ok") return null;
  if (details === undefined || details.state === "loading") {
    return <p className="text-sm text-muted-foreground">Reading…</p>;
  }
  if (details.state === "failed") {
    return (
      <p className="text-sm text-destructive">
        {details.reason === "process_gone" ? ENDED : messageFor(details.reason)}
      </p>
    );
  }
  return (
    <>
      <Section title="Open ports">
        {details.ports === null ? (
          <p className="text-sm text-muted-foreground">ss is not installed on this server.</p>
        ) : details.ports.length === 0 ? (
          <p className="text-sm text-muted-foreground">No listening TCP ports.</p>
        ) : (
          <ul className="flex flex-wrap gap-x-3 gap-y-1">
            {details.ports.map((port) => (
              <li key={`${port.address}:${port.port}`} className="font-mono text-xs">
                {port.address}:{port.port}
              </li>
            ))}
          </ul>
        )}
      </Section>
      <dl>
        <Field title="Open files">{details.files ?? "—"}</Field>
      </dl>
    </>
  );
}

/**
 * One process of the table in full: what the table shows, its whole command line, its cgroup and its parents, and the
 * open ports and open files that megoo-ctl reads on request. A process that has ended keeps its last values. It never
 * shows the process's environment, which often holds secrets.
 */
export function ProcessDetails({
  row,
  ended,
  rows,
  ctl,
  memoryTotal,
  details,
  onSelect,
  onRefresh,
  onClose,
  actions,
}: {
  row: ProcessRow;
  /** The process is gone from the server; `row` is its last sample. */
  ended: boolean;
  /** The whole table, for the parent chain. */
  rows: ProcessRow[];
  ctl: number | null;
  memoryTotal: number;
  details: DetailsState | undefined;
  onSelect: (key: string) => void;
  onRefresh: () => void;
  onClose: () => void;
  /** The action buttons, when the person may act on processes: why they are disabled, or null, and what they start. */
  actions?: { blocked: string | null; onAction: (action: Action) => void };
}) {
  const memory = formatRss(row.rss, memoryTotal);
  const chain = parentChain(rows, row);
  const canRead = ctl !== null && ctl >= 2 && !ended;

  return (
    <aside aria-label="Process details" className="flex min-w-0 flex-col gap-4 rounded-md border p-4 text-sm">
      <div className="flex items-start justify-between gap-2">
        <h3 className="min-w-0 font-semibold break-words">{row.name}</h3>
        <Button variant="ghost" size="icon-sm" aria-label="Close details" onClick={onClose}>
          <X aria-hidden />
        </Button>
      </div>
      {ended && <p className="text-muted-foreground">{ENDED}</p>}
      {row.protected !== null && (
        <p className="text-muted-foreground">Protected: {PROTECTION_TEXT[row.protected]}</p>
      )}
      {actions && <Actions blocked={actions.blocked} onAction={actions.onAction} />}
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2">
        <Field title="PID">
          <span className="font-mono tabular-nums">{row.pid}</span>
        </Field>
        <Field title="User">{row.user}</Field>
        <Field title="State">{stateText(row.state)}</Field>
        <Field title="Threads">{row.threads}</Field>
        <Field title="Priority (nice)">{row.nice}</Field>
        <Field title="Started">{formatStarted(row.started_at)}</Field>
        <Field title="Belongs to">{labelText(row.label)}</Field>
        <Field title="CPU">{formatCpu(row.cpu)}</Field>
        <Field title="Memory">
          {memory.size} <span className="text-muted-foreground">{memory.percent}</span>
        </Field>
      </dl>
      <Section title="Command line">
        <p className="font-mono text-xs break-all whitespace-pre-wrap">{row.cmdline}</p>
      </Section>
      <Section title="Cgroup">
        <p className="font-mono text-xs break-all">{row.cgroup}</p>
      </Section>
      <Section title="Parents">
        {chain.length === 0 ? (
          <p className="text-muted-foreground">No parent in the table.</p>
        ) : (
          <ol aria-label="Parent chain" className="flex flex-col items-start gap-0.5">
            {chain.map((parent) => (
              <li key={keyOf(parent)}>
                <button
                  type="button"
                  className="rounded-sm text-left underline-offset-4 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                  onClick={() => onSelect(keyOf(parent))}
                >
                  {parent.name} ({parent.pid})
                </button>
              </li>
            ))}
          </ol>
        )}
      </Section>
      <div className="flex flex-col gap-3 border-t pt-3">
        {canRead && (
          <Button variant="outline" size="sm" className="self-start" onClick={onRefresh}>
            <RefreshCw aria-hidden />
            Refresh
          </Button>
        )}
        <Reads ctl={ctl} details={details} ended={ended} />
      </div>
    </aside>
  );
}
