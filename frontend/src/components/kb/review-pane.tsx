"use client";

import { BadgeCheck, BookUp, Pencil, RotateCcw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { DeleteEntryDialog } from "@/components/kb/delete-entry-dialog";
import { EntryBody } from "@/components/kb/entry-body";
import { failureOf } from "@/components/kb/history-tab";
import { StateBadge, WrittenBy } from "@/components/kb/state-badge";
import { VersionDiff } from "@/components/kb/version-diff";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { getEntry, getVersion, type KbEntryDetail, restoreEntry, verifyEntry } from "@/lib/kb/api";
import { groupLabel, readyToPromote, TYPE_LABELS } from "@/lib/kb/format";
import { cn } from "@/lib/utils";

type Tab = "changes" | "full";

const TABS: { tab: Tab; label: string }[] = [
  { tab: "changes", label: "Changes" },
  { tab: "full", label: "Full text" },
];

const TAB = "-mb-px border-b-2 px-3 py-2 text-sm font-medium";

/** The entry under review and, when an older version was verified, that version's body to diff against. */
type Read = { id: string; entry: KbEntryDetail; verifiedBody: string | null } | { id: string; error: string };

/** The entry and, when its current version is not the last verified one, the body of the one that was. */
async function readEntry(id: string): Promise<Read> {
  const entry = await getEntry(id);
  const verified = entry.last_verified;
  if (verified === null || verified.version === entry.current_version) return { id, entry, verifiedBody: null };
  const version = await getVersion(id, verified.version);
  return { id, entry, verifiedBody: version.body };
}

function Changes({ entry, verifiedBody }: { entry: KbEntryDetail; verifiedBody: string | null }) {
  const verified = entry.last_verified;
  if (verified === null) {
    return <p className="text-sm text-muted-foreground">A new entry: nothing verified to compare with.</p>;
  }
  if (verifiedBody === null) {
    return (
      <p className="text-sm text-muted-foreground">Nothing changed since version {verified.version} was verified.</p>
    );
  }
  return (
    <div className="space-y-2">
      <p className="text-sm text-muted-foreground">
        Version {entry.current_version}: what changed since version {verified.version} was verified.
      </p>
      <VersionDiff before={verifiedBody} after={entry.body} />
    </div>
  );
}

/**
 * The review queue's pane: the selected entry with Changes (the diff against its last verified version) and Full
 * text. An unreviewed entry offers Verify, Edit, Restore of the last verified version and Delete; a verified one that
 * is stale or ready to promote offers Verify again and Edit. A resolution that worked twice also offers Promote to
 * runbook. `onDone` follows a write that changes the entry's place in the queue.
 */
export function ReviewPane({ entryId, onDone }: { entryId: string; onDone: (id: string) => void }) {
  const [read, setRead] = useState<Read | null>(null);
  const [tab, setTab] = useState<Tab>("changes");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    let live = true;
    readEntry(entryId).then(
      (answer) => live && setRead(answer),
      (e: unknown) => live && setRead({ id: entryId, error: failureOf(e) }),
    );
    return () => {
      live = false;
    };
  }, [entryId]);

  // A read of the entry shown before is never drawn under another entry's actions.
  const current = read !== null && read.id === entryId ? read : null;

  async function act(write: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await write();
      onDone(entryId);
    } catch (e) {
      setError(failureOf(e));
    }
    setBusy(false);
  }

  let content: React.ReactNode;
  if (current === null) {
    content = <Skeleton className="h-64 w-full" />;
  } else if ("error" in current) {
    content = <Alert variant="destructive">{current.error}</Alert>;
  } else {
    const { entry, verifiedBody } = current;
    const verified = entry.last_verified;
    const unreviewed = entry.state === "unreviewed";
    content = (
      <>
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-lg font-semibold tracking-tight">{entry.title}</h3>
          <StateBadge entry={entry} />
        </div>
        <p className="text-sm text-muted-foreground">
          {groupLabel(entry)} · {TYPE_LABELS[entry.type]} · Written by <WrittenBy by={entry} />
        </p>
        <div role="group" aria-label="Actions" className="flex flex-wrap gap-2">
          <Button disabled={busy} onClick={() => void act(() => verifyEntry(entry.id, entry.current_version))}>
            <BadgeCheck aria-hidden />
            {unreviewed ? "Verify" : "Verify again"}
          </Button>
          {readyToPromote(entry) && (
            <Button variant="outline" asChild>
              <Link href={`/knowledge-base/new?from=${entry.id}`}>
                <BookUp aria-hidden />
                Promote to runbook
              </Link>
            </Button>
          )}
          <Button variant="outline" asChild>
            <Link href={`/knowledge-base/${entry.id}/edit`}>
              <Pencil aria-hidden />
              Edit
            </Link>
          </Button>
          {unreviewed && verified !== null && verified.version !== entry.current_version && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => void act(() => restoreEntry(entry.id, verified.version, entry.current_version))}
            >
              <RotateCcw aria-hidden />
              {`Restore v${verified.version}`}
            </Button>
          )}
          {unreviewed && (
            <Button variant="outline" disabled={busy} onClick={() => setDeleting(true)}>
              <Trash2 aria-hidden />
              Delete
            </Button>
          )}
        </div>
        {error && <Alert variant="destructive">{error}</Alert>}
        <div role="tablist" aria-label="Review" className="flex gap-1 border-b">
          {TABS.map(({ tab: name, label }) => (
            <button
              key={name}
              type="button"
              role="tab"
              aria-selected={name === tab}
              className={cn(
                TAB,
                name === tab ? "border-ring text-foreground" : "border-transparent text-muted-foreground",
              )}
              onClick={() => setTab(name)}
            >
              {label}
            </button>
          ))}
        </div>
        {tab === "changes" ? <Changes entry={entry} verifiedBody={verifiedBody} /> : <EntryBody text={entry.body} />}
        {unreviewed && (
          <DeleteEntryDialog
            entry={entry}
            open={deleting}
            onOpenChange={setDeleting}
            onDeleted={() => {
              setDeleting(false);
              onDone(entry.id);
            }}
          />
        )}
      </>
    );
  }

  return (
    <section aria-label="Entry under review" className="min-w-0 space-y-4">
      {content}
    </section>
  );
}
