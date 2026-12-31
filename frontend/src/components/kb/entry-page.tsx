"use client";

import { BadgeCheck, BookUp, Ellipsis, Pencil, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { CommandsTable } from "@/components/kb/commands-table";
import { DeleteEntryDialog } from "@/components/kb/delete-entry-dialog";
import { EntryBody } from "@/components/kb/entry-body";
import { FactsCard } from "@/components/kb/facts-card";
import { failureOf, HistoryTab } from "@/components/kb/history-tab";
import { StateBadge, WrittenBy } from "@/components/kb/state-badge";
import { WorkedList } from "@/components/kb/worked-list";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api";
import { type EntryRef, getEntry, type KbEntryDetail, verifyEntry } from "@/lib/kb/api";
import { dateLabel, groupLabel, readyToPromote, TYPE_LABELS } from "@/lib/kb/format";
import { cn } from "@/lib/utils";

type Tab = "read" | "history";

const TABS: { tab: Tab; label: string }[] = [
  { tab: "read", label: "Read" },
  { tab: "history", label: "History" },
];

const TAB = "-mb-px border-b-2 px-3 py-2 text-sm font-medium";
const LINK = "text-cyan-ink underline underline-offset-4";

/** One row of the side panel. */
function Fact({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <dt className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">{term}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  );
}

function EntryLink({ to }: { to: EntryRef }) {
  return (
    <Link href={`/knowledge-base/${to.id}`} className={LINK}>
      {to.title}
    </Link>
  );
}

/**
 * The side panel of Read: what the entry is, whom it is about, who wrote it, when it was last verified, and the
 * entries and the chat it comes from.
 */
function SidePanel({ entry }: { entry: KbEntryDetail }) {
  const verified = entry.last_verified;
  return (
    <aside aria-label="About this entry" className="rounded-md border p-4">
      <dl className="space-y-3">
        <Fact term="Type">{TYPE_LABELS[entry.type]}</Fact>
        <Fact term="Group">{groupLabel(entry)}</Fact>
        <Fact term="Linked servers">
          {entry.servers.length === 0 ? (
            <span className="text-muted-foreground">None</span>
          ) : (
            <ul className="space-y-1">
              {entry.servers.map((server, i) => (
                <li key={server.id ?? `gone-${i}`}>
                  {/* A server removed since the version was saved has no page to open. */}
                  {server.id === null ? (
                    server.name
                  ) : (
                    <Link href={`/servers/${server.id}`} className={LINK}>
                      {server.name}
                    </Link>
                  )}
                </li>
              ))}
            </ul>
          )}
        </Fact>
        <Fact term="Tags">
          {entry.tags.length === 0 ? (
            <span className="text-muted-foreground">None</span>
          ) : (
            <span className="flex flex-wrap gap-1">
              {entry.tags.map((tag) => (
                <Badge key={tag} variant="secondary">
                  {tag}
                </Badge>
              ))}
            </span>
          )}
        </Fact>
        <Fact term="Written by">
          <WrittenBy by={entry} />
        </Fact>
        <Fact term="Last verified">
          {verified === null ? (
            <span className="text-muted-foreground">Never</span>
          ) : (
            `${dateLabel(verified.at)}${verified.by_name ? ` by ${verified.by_name}` : ""}, version ${verified.version}`
          )}
        </Fact>
        <Fact term="Version">{entry.current_version}</Fact>
        {entry.promoted_from && (
          <Fact term="Promoted from">
            <EntryLink to={entry.promoted_from} />
          </Fact>
        )}
        {entry.promoted_to && (
          <Fact term="Promoted to">
            <EntryLink to={entry.promoted_to} />
          </Fact>
        )}
        {entry.agent_session && (
          <Fact term="Agent session">
            <Link href={`/assistant?session=${entry.agent_session.id}`} className={LINK}>
              {entry.agent_session.title ?? "Untitled"}
            </Link>
          </Fact>
        )}
      </dl>
    </aside>
  );
}

/** A server profile's body: what people and agents wrote, beside the facts the platform fills in. */
function Notes({ entry }: { entry: KbEntryDetail }) {
  return (
    <section className="space-y-2">
      <h3 className="text-base font-semibold">Notes</h3>
      {entry.body.trim() === "" ? (
        <p className="text-sm text-muted-foreground">
          Nobody has written notes yet.
          {entry.can_manage && (
            <>
              {" "}
              <Link href={`/knowledge-base/${entry.id}/edit`} className={LINK}>
                Edit
              </Link>
            </>
          )}
        </p>
      ) : (
        <EntryBody text={entry.body} />
      )}
    </section>
  );
}

/** Read's main column: a profile's facts, the text, then where the entry worked and the commands behind it. */
function ReadColumn({ entry }: { entry: KbEntryDetail }) {
  return (
    <div className="min-w-0 space-y-6">
      {entry.facts && <FactsCard facts={entry.facts} />}
      {entry.type === "server_profile" ? <Notes entry={entry} /> : <EntryBody text={entry.body} />}
      {entry.worked.length > 0 && <WorkedList worked={entry.worked} />}
      {entry.commands.length > 0 && <CommandsTable commands={entry.commands} />}
    </div>
  );
}

/**
 * An entry's page: its title and state, Read (the entry beside the side panel) and History. People who manage the
 * entry get Edit, Verify while it is unreviewed, Promote to runbook once a resolution worked twice, and Delete in a
 * menu. Nobody edits an interaction summary.
 */
export function EntryPage({ entryId }: { entryId: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const [tab, setTab] = useState<Tab>(params.get("tab") === "history" ? "history" : "read");
  // What the editor's save wrote, kept while the tabs change the address.
  const [saved] = useState(() => ({ version: params.get("saved"), markers: params.getAll("marker") }));
  const [entry, setEntry] = useState<KbEntryDetail | null>(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [verifying, setVerifying] = useState(false);
  const [deleting, setDeleting] = useState(false);
  // Only the latest read's answer is applied.
  const reads = useRef(0);

  const load = useCallback(() => {
    const read = ++reads.current;
    return getEntry(entryId).then(
      (answer) => {
        if (reads.current === read) setEntry(answer);
      },
      (e: unknown) => {
        if (reads.current !== read) return;
        if (e instanceof ApiError && e.status === 404) setMissing(true);
        else setError(failureOf(e));
      },
    );
  }, [entryId]);

  useEffect(() => {
    void load();
  }, [load]);

  function showTab(to: Tab) {
    setTab(to);
    router.replace(`/knowledge-base/${entryId}` + (to === "read" ? "" : `?tab=${to}`), { scroll: false });
  }

  async function verify(current: KbEntryDetail) {
    setVerifying(true);
    setError(null);
    try {
      await verifyEntry(current.id, current.current_version);
      await load();
    } catch (e) {
      setError(failureOf(e));
    }
    setVerifying(false);
  }

  function changed() {
    setError(null);
    void load();
  }

  if (missing) {
    return (
      <Card>
        <CardContent className="space-y-4">
          <p>This entry does not exist, or you cannot see it.</p>
          <Button variant="outline" asChild>
            <Link href="/knowledge-base">Back to the knowledge base</Link>
          </Button>
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      {saved.version !== null && (
        <Alert>
          <p>{`Saved as version ${saved.version}`}</p>
          {saved.markers.length > 0 && <p>{`Replaced with markers: ${saved.markers.join(", ")}`}</p>}
        </Alert>
      )}
      {error && <Alert variant="destructive">{error}</Alert>}
      {entry === null ? (
        !error && <Skeleton className="h-64 w-full" />
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-xl font-semibold tracking-tight">{entry.title}</h2>
              <StateBadge entry={entry} />
            </div>
            {entry.can_manage && (
              <div className="flex flex-wrap gap-2">
                {entry.type !== "interaction_summary" && (
                  <Button variant="outline" asChild>
                    <Link href={`/knowledge-base/${entry.id}/edit`}>
                      <Pencil aria-hidden />
                      Edit
                    </Link>
                  </Button>
                )}
                {entry.state === "unreviewed" && (
                  <Button disabled={verifying} onClick={() => void verify(entry)}>
                    <BadgeCheck aria-hidden />
                    Verify
                  </Button>
                )}
                {readyToPromote(entry) && (
                  <Button variant="outline" asChild>
                    <Link href={`/knowledge-base/new?from=${entry.id}`}>
                      <BookUp aria-hidden />
                      Promote to runbook
                    </Link>
                  </Button>
                )}
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="outline" size="icon" aria-label="More actions">
                      <Ellipsis aria-hidden />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem variant="destructive" onSelect={() => setDeleting(true)}>
                      <Trash2 aria-hidden />
                      Delete
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            )}
          </div>
          <div role="tablist" aria-label="Entry" className="flex gap-1 border-b">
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
                onClick={() => showTab(name)}
              >
                {label}
              </button>
            ))}
          </div>
          {tab === "read" ? (
            <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_18rem]">
              <ReadColumn entry={entry} />
              <SidePanel entry={entry} />
            </div>
          ) : (
            <HistoryTab entry={entry} onChanged={changed} />
          )}
          {entry.can_manage && (
            <DeleteEntryDialog
              entry={entry}
              open={deleting}
              onOpenChange={setDeleting}
              onDeleted={() => router.push("/knowledge-base")}
            />
          )}
        </>
      )}
    </div>
  );
}
