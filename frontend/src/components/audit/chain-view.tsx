"use client";

import {
  ArrowLeft,
  Bell,
  Bot,
  ChevronDown,
  ChevronRight,
  type LucideIcon,
  Monitor,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ActorBadge } from "@/components/audit/actor-badge";
import { EventPanel } from "@/components/audit/event-panel";
import { formatTime } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { riskOf } from "@/lib/assistant/risk";
import { type AuditEvent, type ChainItem, type ChainNode, type ChainOut, readChain } from "@/lib/audit/api";
import { DEFAULT_FILTERS, addressOf } from "@/lib/audit/filters";
import { actorTypeOf } from "@/lib/audit/format";
import type { Reader } from "@/lib/audit/links";
import { messageFor } from "@/lib/auth/messages";

const KINDS: Record<string, { label: string; icon: LucideIcon }> = {
  alert: { label: "Alert", icon: Bell },
  agent_session: { label: "Agent session", icon: Bot },
  proposal: { label: "Proposal", icon: ShieldCheck },
  execution: { label: "Execution", icon: Terminal },
  remote_session: { label: "Remote session", icon: Monitor },
};

function kindOf(kind: string): { label: string; icon: LucideIcon } {
  return Object.hasOwn(KINDS, kind) ? KINDS[kind] : { label: kind, icon: ShieldCheck };
}

function detailOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

function seqOf(value: string | null): number | null {
  return value !== null && /^\d+$/.test(value) ? Number(value) : null;
}

/** The event lines the tree draws, at any depth. */
function linesOf(items: ChainItem[]): number {
  return items.reduce((n, item) => n + (item.type === "event" ? 1 : linesOf(item.node.items)), 0);
}

function Line({ event: e, onOpen }: { event: AuditEvent; onOpen: (seq: number) => void }) {
  return (
    <button
      type="button"
      data-testid="chain-line"
      className="flex w-full flex-wrap items-center gap-2 rounded-md px-2 py-1 text-left text-sm hover:bg-muted"
      onClick={() => onOpen(e.seq)}
    >
      <span className="whitespace-nowrap text-muted-foreground">{formatTime(e.time)}</span>
      <ActorBadge type={actorTypeOf(e)} />
      <span>{e.actor.name}</span>
      <span className="font-mono text-xs">{e.action}</span>
    </button>
  );
}

function Items({ items, onOpen }: { items: ChainItem[]; onOpen: (seq: number) => void }) {
  return (
    <ul className="flex flex-col gap-1">
      {items.map((item) =>
        item.type === "event" ? (
          <li key={`event-${item.event.seq}`}>
            <Line event={item.event} onOpen={onOpen} />
          </li>
        ) : (
          <li key={`${item.node.kind}-${item.node.id}`}>
            <NodeView node={item.node} onOpen={onOpen} />
          </li>
        ),
      )}
    </ul>
  );
}

/** One node of the chain: its kind, title, status and risk, and what came from it, open until collapsed. */
function NodeView({ node, onOpen }: { node: ChainNode; onOpen: (seq: number) => void }) {
  const [open, setOpen] = useState(true);
  const { label, icon: Icon } = kindOf(node.kind);
  const risk = node.risk_class === null ? null : riskOf(node.risk_class);
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <div className="flex flex-col gap-1">
      <div data-testid="chain-node" data-kind={node.kind} className="flex flex-wrap items-center gap-2 py-1">
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="size-6"
          aria-expanded={open}
          aria-label={`${open ? "Collapse" : "Expand"} ${node.title} ${label.toLowerCase()}`}
          onClick={() => setOpen((o) => !o)}
        >
          <Chevron />
        </Button>
        <Icon role="img" aria-label={label} className="size-4 text-muted-foreground" />
        <span className="font-medium">{node.title}</span>
        {node.status !== null && <Badge variant="outline">{node.status}</Badge>}
        {risk !== null && (
          <Badge variant="outline" className={`${risk.text} ${risk.border}`}>
            {risk.label}
          </Badge>
        )}
      </div>
      {open && node.items.length > 0 && (
        <div className="ml-3 border-l border-line pl-4">
          <Items items={node.items} onOpen={onOpen} />
        </div>
      )}
    </div>
  );
}

function Header({ chain, onBack }: { chain: ChainOut | null; onBack: () => void }) {
  const lines = chain?.root ? linesOf([{ type: "node", node: chain.root }]) : null;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
      <Button type="button" variant="outline" size="sm" onClick={onBack}>
        <ArrowLeft />
        Back to the Timeline
      </Button>
      {lines !== null && (
        <span className="text-sm font-medium">
          {lines.toLocaleString("en-US")} {lines === 1 ? "event" : "events"}
        </span>
      )}
      {chain?.first_time && chain.last_time && (
        <span className="text-sm text-muted-foreground">
          {`From ${formatTime(chain.first_time)} to ${formatTime(chain.last_time)}`}
        </span>
      )}
      {chain?.truncated && <span className="text-sm text-amber-ink">Showing the earliest 2,000 events</span>}
    </div>
  );
}

/**
 * Everything that came from the event `seq` (`?chain=<seq>`): the tree of its top ancestor, cut to what the reader
 * may see. A line opens its event (`?event=<seq>`) in the same side panel as the Timeline.
 */
export function ChainView({ seq, reader }: { seq: number; reader: Reader }) {
  const router = useRouter();
  const params = useSearchParams();
  const address = params.toString();
  const open = seqOf(params.get("event"));
  const view = params.get("view");
  const [state, setState] = useState<{ seq: number; chain: ChainOut | null; error: string | null } | null>(null);

  useEffect(() => {
    let live = true;
    readChain(seq).then(
      (chain) => live && setState({ seq, chain, error: null }),
      (e: unknown) => live && setState({ seq, chain: null, error: detailOf(e) }),
    );
    return () => {
      live = false;
    };
  }, [seq]);

  /** The Audit page's address with `changes` applied; a null value drops its key. */
  function go(changes: Record<string, string | null>) {
    const target = new URLSearchParams(address);
    for (const [key, value] of Object.entries(changes)) {
      if (value === null) target.delete(key);
      else target.set(key, value);
    }
    router.replace(`/audit?${target}`, { scroll: false });
  }

  /** The view's timeline, without the chain, and with `filters` when given. */
  function back(filters: URLSearchParams = new URLSearchParams()) {
    const target = new URLSearchParams(view === null ? {} : { view });
    for (const [key, value] of filters) target.set(key, value);
    const text = target.toString();
    router.replace(text === "" ? "/audit" : `/audit?${text}`, { scroll: false });
  }

  const current = state?.seq === seq ? state : null;
  const onOpen = (event: number) => go({ event: String(event) });
  return (
    <div className="flex flex-col gap-4">
      <Header chain={current?.chain ?? null} onBack={() => back()} />
      {current === null && <p className="text-sm text-muted-foreground">Loading…</p>}
      {current?.error === "not_found" && <p className="text-sm">This event does not exist or you may not see it</p>}
      {current?.error && current.error !== "not_found" && (
        <Alert variant="destructive">{messageFor(current.error)}</Alert>
      )}
      {current?.chain && current.chain.root === null && <p className="text-sm">This event has no chain</p>}
      {current?.chain?.root && <NodeView node={current.chain.root} onOpen={onOpen} />}
      {open !== null && (
        <EventPanel
          key={open}
          seq={open}
          reader={reader}
          onClose={() => go({ event: null })}
          onFilter={(narrowed) => back(addressOf({ ...DEFAULT_FILTERS, ...narrowed }))}
          onChain={(chain) => go({ chain: String(chain), event: null })}
        />
      )}
    </div>
  );
}
