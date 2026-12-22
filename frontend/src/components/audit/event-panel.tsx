"use client";

import Link from "next/link";
import { type ReactNode, useEffect, useState } from "react";
import { ActorBadge } from "@/components/audit/actor-badge";
import { formatTime } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { ApiError } from "@/lib/api";
import { riskOf } from "@/lib/assistant/risk";
import { type AuditEvent, type OutputOut, readEvent, readOutput } from "@/lib/audit/api";
import type { AuditFilters, Result } from "@/lib/audit/filters";
import { RESULT_LABELS, actorTypeOf } from "@/lib/audit/format";
import { type Reader, linksOf } from "@/lib/audit/links";
import { messageFor } from "@/lib/auth/messages";

const PRE = "overflow-x-auto rounded-md border border-line bg-surface-2 p-2 font-mono text-xs whitespace-pre-wrap";

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

function json(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">{title}</h3>
      {children}
    </section>
  );
}

/** Label and value pairs; a value left out is not shown. */
function Fields({ rows }: { rows: [string, ReactNode, string?][] }) {
  return (
    <dl className="grid grid-cols-[9rem_1fr] gap-x-3 gap-y-1 text-sm">
      {rows
        .filter(([, value]) => value !== null && value !== undefined && value !== "")
        .map(([label, value, className]) => (
          <div key={label} className="contents">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className={`break-all ${className ?? ""}`}>{value}</dd>
          </div>
        ))}
    </dl>
  );
}

function resultLabel(result: string): string {
  return Object.hasOwn(RESULT_LABELS, result) ? RESULT_LABELS[result as Result] : result;
}

function mfaLabel(mfa: boolean | null): string | null {
  return mfa === null ? null : mfa ? "Yes" : "No";
}

/** The before and after of a change; a change in another shape is shown whole. */
function Change({ change }: { change: Record<string, unknown> }) {
  if (!("before" in change) && !("after" in change)) {
    return <pre aria-label="Change" className={PRE}>{json(change)}</pre>;
  }
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      <div className="flex flex-col gap-1">
        <span className="text-xs text-muted-foreground">Before</span>
        <pre aria-label="Before" className={PRE}>{json(change.before ?? null)}</pre>
      </div>
      <div className="flex flex-col gap-1">
        <span className="text-xs text-muted-foreground">After</span>
        <pre aria-label="After" className={PRE}>{json(change.after ?? null)}</pre>
      </div>
    </div>
  );
}

/** The execution's output, read only when asked for. */
function Output({ seq }: { seq: number }) {
  const [output, setOutput] = useState<OutputOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function show() {
    setLoading(true);
    setError(null);
    try {
      setOutput(await readOutput(seq));
    } catch (e) {
      setError(detailOf(e));
    } finally {
      setLoading(false);
    }
  }

  if (output === null) {
    return (
      <div className="flex flex-col gap-2">
        {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
        <Button variant="outline" size="sm" className="self-start" disabled={loading} onClick={show}>
          Show output
        </Button>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-1">
      <pre aria-label="Output" className={`${PRE} max-h-80`}>{output.output ?? ""}</pre>
      {output.truncated && (
        <p className="text-xs text-muted-foreground">The output was cut at its size limit: this is its start.</p>
      )}
      {output.exit_status !== null && <p className="text-xs">Exit status {output.exit_status}</p>}
    </div>
  );
}

function Body({
  event: e,
  reader,
  onFilter,
  onChain,
}: {
  event: AuditEvent;
  reader: Reader;
  onFilter: (filters: Partial<AuditFilters>) => void;
  onChain: (seq: number) => void;
}) {
  const links = linksOf(e, reader);
  const risk = e.risk_class === null ? null : riskOf(e.risk_class);
  const contextIds = Object.entries(e.context);
  const pages: [string, string | null][] = [
    ["Transcript", links.transcript],
    ["Recording at this moment", links.recording],
    ["Approval", links.approval],
    ["Server", links.server],
    ["Open entry", links.entry],
  ];
  const linked = pages.filter((page): page is [string, string] => page[1] !== null);
  const { session, person } = links;
  return (
    <div className="flex flex-col gap-5 px-4 pb-6">
      <Section title="Summary">
        <Fields
          rows={[
            ["Time", formatTime(e.time)],
            ["Action", e.action, "font-mono"],
            ["Category", e.category],
            ["Result", resultLabel(e.result)],
            ["Risk", risk?.label],
          ]}
        />
      </Section>
      <Section title="Actor">
        <span className="flex items-center gap-2 text-sm">
          <ActorBadge type={actorTypeOf(e)} />
          <span>{e.actor.name}</span>
        </span>
        <Fields
          rows={[
            ["ID", e.actor.id, "font-mono"],
            ...Object.entries(e.actor.details).map(
              ([key, value]): [string, ReactNode, string] => [key, String(value), "font-mono"],
            ),
            ["On behalf of", e.on_behalf_of?.name ?? e.on_behalf_of?.id],
          ]}
        />
      </Section>
      {e.target !== null && (
        <Section title="Target">
          <Fields
            rows={[
              ["Type", e.target.type],
              ["Name", e.target.name],
              ["ID", e.target.id, "font-mono"],
            ]}
          />
        </Section>
      )}
      <Section title="Source">
        <Fields
          rows={[
            ["Address", e.source.ip ?? "—", "font-mono"],
            ["User agent", e.source.user_agent],
            ["Sign-in method", e.source.auth_method],
            ["MFA", mfaLabel(e.source.mfa)],
          ]}
        />
      </Section>
      {contextIds.length > 0 && (
        <Section title="Context">
          <Fields rows={contextIds.map(([key, value]): [string, ReactNode, string] => [key, value, "font-mono"])} />
        </Section>
      )}
      {e.reason && (
        <Section title="Reason">
          <p className="text-sm whitespace-pre-wrap">{e.reason}</p>
        </Section>
      )}
      {e.change !== null && (
        <Section title="Change">
          <Change change={e.change} />
        </Section>
      )}
      {e.result_detail !== null && (
        <Section title="Result detail">
          <pre aria-label="Result detail" className={PRE}>{json(e.result_detail)}</pre>
        </Section>
      )}
      {links.output && (
        <Section title="Output">
          <Output seq={e.seq} />
        </Section>
      )}
      <Section title="Links">
        <div className="flex flex-wrap gap-2">
          {linked.map(([label, href]) => (
            <Button key={label} asChild variant="outline" size="sm">
              <Link href={href}>{label}</Link>
            </Button>
          ))}
          <Button
            variant="outline"
            size="sm"
            disabled={!links.chain}
            title={links.chain ? undefined : "This event has no chain"}
            onClick={() => onChain(e.seq)}
          >
            Show the chain
          </Button>
          {session !== null && (
            <Button variant="outline" size="sm" onClick={() => onFilter({ session })}>
              Only this session
            </Button>
          )}
          {person !== null && (
            <Button variant="outline" size="sm" onClick={() => onFilter({ person })}>
              Only this person
            </Button>
          )}
        </div>
      </Section>
      <Section title="Raw event">
        <pre aria-label="Raw event" className={`${PRE} max-h-96`}>{json(e)}</pre>
      </Section>
      <Section title="Hash">
        <Fields
          rows={[
            ["Hash", e.hash, "font-mono text-xs"],
            ["Previous hash", e.prev_hash, "font-mono text-xs"],
          ]}
        />
      </Section>
    </div>
  );
}

/** One event in a side panel: every field, the raw event, and what it links to for this reader. */
export function EventPanel({
  seq,
  reader,
  onClose,
  onFilter,
  onChain,
}: {
  seq: number;
  reader: Reader;
  onClose: () => void;
  onFilter: (filters: Partial<AuditFilters>) => void;
  /** Shows the chain the event belongs to. */
  onChain: (seq: number) => void;
}) {
  const [state, setState] = useState<{ seq: number; event: AuditEvent | null; error: string | null } | null>(null);

  useEffect(() => {
    let live = true;
    readEvent(seq).then(
      (event) => live && setState({ seq, event, error: null }),
      (e: unknown) => live && setState({ seq, event: null, error: detailOf(e) }),
    );
    return () => {
      live = false;
    };
  }, [seq]);

  const current = state?.seq === seq ? state : null;
  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-[34rem]">
        <SheetHeader>
          <SheetTitle>Event {seq}</SheetTitle>
          <SheetDescription>Every field of this event, and what it links to.</SheetDescription>
        </SheetHeader>
        {current === null && <p className="px-4 text-sm text-muted-foreground">Loading…</p>}
        {current?.error === "not_found" && (
          <p className="px-4 text-sm">This event does not exist or you may not see it</p>
        )}
        {current?.error && current.error !== "not_found" && (
          <div className="px-4">
            <Alert variant="destructive">{messageFor(current.error)}</Alert>
          </div>
        )}
        {current?.event && <Body event={current.event} reader={reader} onFilter={onFilter} onChain={onChain} />}
      </SheetContent>
    </Sheet>
  );
}
