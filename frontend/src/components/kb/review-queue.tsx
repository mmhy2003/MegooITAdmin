"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { ReviewPane } from "@/components/kb/review-pane";
import { Skeleton } from "@/components/ui/skeleton";
import type { KbEntry, KbReview } from "@/lib/kb/api";
import { dateLabel, TYPE_LABELS } from "@/lib/kb/format";
import { cn } from "@/lib/utils";

type Props = {
  review: KbReview | null;
  /** Reads the queue again, with the tab's count; null when the read failed. */
  onReload: () => Promise<KbReview | null>;
};

function rowsOf(review: KbReview): KbEntry[] {
  return [...review.unreviewed, ...review.stale];
}

function Row({ entry, selected, onSelect }: { entry: KbEntry; selected: boolean; onSelect: (id: string) => void }) {
  return (
    <button
      type="button"
      aria-current={selected ? "true" : undefined}
      className={cn(
        "flex w-full flex-col items-start gap-1 rounded-md border p-2 text-left text-sm hover:bg-accent",
        selected ? "border-ring bg-accent" : "border-transparent",
      )}
      onClick={() => onSelect(entry.id)}
    >
      <span className="w-full truncate font-medium">{entry.title}</span>
      <span className="w-full truncate text-xs text-muted-foreground">
        {entry.group_name ?? "Platform"} · {TYPE_LABELS[entry.type]} · {entry.author_name}
      </span>
      <time dateTime={entry.updated_at} className="text-xs text-muted-foreground">
        {dateLabel(entry.updated_at)}
      </time>
    </button>
  );
}

function Section({
  title,
  entries,
  selectedId,
  onSelect,
}: {
  title: string;
  entries: KbEntry[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  if (entries.length === 0) return null;
  return (
    <div className="space-y-1">
      <h3 className="px-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">{title}</h3>
      <ul aria-label={title} className="flex flex-col gap-1">
        {entries.map((entry) => (
          <li key={entry.id}>
            <Row entry={entry} selected={entry.id === selectedId} onSelect={onSelect} />
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * The Review queue tab: the unreviewed entries and those verified long ago, beside the selected one's pane. The
 * selection is kept in the address (`?entry=`); without one the first row is selected. After a write the queue is read
 * again and the row that took the done one's place is selected.
 */
export function ReviewQueue({ review, onReload }: Props) {
  const router = useRouter();
  const params = useSearchParams();
  const [chosen, setChosen] = useState<string | null>(() => params.get("entry"));

  function select(id: string | null) {
    setChosen(id);
    const query = new URLSearchParams(params);
    if (id === null) query.delete("entry");
    else query.set("entry", id);
    router.replace(`/knowledge-base?${query}`, { scroll: false });
  }

  if (review === null) return <Skeleton className="h-64 w-full" />;

  const rows = rowsOf(review);
  if (rows.length === 0) return <p className="p-2 text-sm text-muted-foreground">Nothing waits for review.</p>;
  const selectedId = rows.some((row) => row.id === chosen) ? chosen : rows[0].id;

  async function done(id: string) {
    const at = rows.findIndex((row) => row.id === id);
    const fresh = await onReload();
    if (fresh === null) return;
    const next = rowsOf(fresh);
    select(next.length === 0 ? null : next[Math.min(Math.max(at, 0), next.length - 1)].id);
  }

  return (
    <div className="grid gap-4 md:grid-cols-[22rem_1fr]">
      <div className="flex min-h-0 flex-col gap-3">
        <Section title="Unreviewed" entries={review.unreviewed} selectedId={selectedId} onSelect={select} />
        <Section title="Verified long ago" entries={review.stale} selectedId={selectedId} onSelect={select} />
      </div>
      {selectedId !== null && <ReviewPane key={selectedId} entryId={selectedId} onDone={(id) => void done(id)} />}
    </div>
  );
}
