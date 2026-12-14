"use client";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { ProposalSummary } from "@/lib/assistant/api";
import { riskOf } from "@/lib/assistant/risk";
import { rowMeta, rowStatus, rowTitle } from "@/lib/inbox/rows";
import { cn } from "@/lib/utils";

/** The inbox's rows: each names its risk, what and where, for whom, when, and what it waits for. */

type Props = {
  items: ProposalSummary[];
  selectedId: string | null;
  /** The clock the rows' status is read against, so a lapsed row says Expired. */
  now: Date;
  onSelect: (id: string) => void;
  emptyText: string;
  /** Given while there is an older page to read. */
  onLoadMore?: () => void;
};

const CREATED_FORMAT = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

export function ProposalList({ items, selectedId, now, onSelect, emptyText, onLoadMore }: Props) {
  return (
    <div className="flex min-h-0 flex-col gap-2">
      {items.length === 0 && <p className="p-2 text-sm text-muted-foreground">{emptyText}</p>}
      <ul aria-label="Proposals" className="flex min-h-0 flex-col gap-1 overflow-y-auto">
        {items.map((item) => (
          <li key={item.id}>
            <ProposalRow item={item} selected={item.id === selectedId} now={now} onSelect={onSelect} />
          </li>
        ))}
      </ul>
      {onLoadMore !== undefined && (
        <Button type="button" size="sm" variant="ghost" onClick={onLoadMore}>
          Load more
        </Button>
      )}
    </div>
  );
}

function ProposalRow({
  item,
  selected,
  now,
  onSelect,
}: {
  item: ProposalSummary;
  selected: boolean;
  now: Date;
  onSelect: (id: string) => void;
}) {
  const risk = riskOf(item.risk_class);
  const status = rowStatus(item, now);
  return (
    <button
      type="button"
      aria-current={selected ? "true" : undefined}
      className={cn(
        "flex w-full flex-col items-start gap-1 rounded-md border p-2 text-left text-sm hover:bg-accent",
        selected ? "border-ring bg-accent" : "border-transparent",
      )}
      onClick={() => onSelect(item.id)}
    >
      <span className="flex w-full items-center gap-2">
        <Badge variant="outline" className={cn("px-1 py-0 text-[10px]", risk.text, risk.bg, risk.border)}>
          {risk.label}
        </Badge>
        <span className="truncate font-mono text-xs">{rowTitle(item)}</span>
      </span>
      <span className="w-full truncate text-xs text-muted-foreground">{rowMeta(item)}</span>
      <span className="flex w-full items-center gap-2 text-xs text-muted-foreground">
        <time dateTime={item.created_at}>{CREATED_FORMAT.format(new Date(item.created_at))}</time>
        {status === "Needs you" ? (
          <Badge variant="outline" className="ml-auto border-amber px-1 py-0 text-[10px] text-amber-ink">
            {status}
          </Badge>
        ) : (
          <span className="ml-auto truncate">{status}</span>
        )}
      </span>
    </button>
  );
}
