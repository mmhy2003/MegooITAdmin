"use client";

import { Plus } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { EntryFilters } from "@/components/kb/entry-filters";
import { EntryTable } from "@/components/kb/entry-table";
import { ReviewQueue } from "@/components/kb/review-queue";
import type { Me } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import type { ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { getReview, type KbHit, type KbReview, listEntries } from "@/lib/kb/api";
import { filtersOf, type KbFilters, type KbView, queryOf, viewOf } from "@/lib/kb/filters";
import type { Server } from "@/lib/servers";
import { cn } from "@/lib/utils";

const TAB = "-mb-px border-b-2 px-3 py-2 text-sm font-medium";

type Context = { me: Me; groups: ServerGroup[]; servers: Server[] };
type Entries = { items: KbHit[]; page: number; hasMore: boolean };

function errorOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

function addressOf(view: KbView, f: KbFilters): string {
  const query = queryOf(view, f);
  return query ? `/knowledge-base?${query}` : "/knowledge-base";
}

/** An Owner, or an Admin of any group, may write and verify entries somewhere, so sees New entry and the queue. */
function managesSome(me: Me): boolean {
  return me.user.platform_role === "owner" || me.grants.some((g) => g.role === "admin");
}

/**
 * The Knowledge base page: the Entries tab for everyone, and the Review queue tab for a person who may verify. The tab
 * and the Entries tab's filters are kept in the address.
 */
export function KbPage() {
  const router = useRouter();
  const params = useSearchParams();
  const filters = filtersOf(params);
  const key = queryOf("entries", filters);
  const [context, setContext] = useState<Context | null>(null);
  const [entries, setEntries] = useState<Entries | null>(null);
  // The review queue, read for a person who may verify; its length is the tab's count.
  const [review, setReview] = useState<KbReview | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Each read of the entries takes a number; an answer is applied only while its read is still the latest.
  const reads = useRef(0);

  const reloadReview = useCallback(
    () =>
      getReview().then(
        (read) => {
          setReview(read);
          return read;
        },
        (e: unknown) => {
          setError(errorOf(e));
          return null;
        },
      ),
    [],
  );

  useEffect(() => {
    Promise.all([
      apiFetch<Me>("/auth/me"),
      apiFetch<ServerGroup[]>("/server-groups"),
      apiFetch<Server[]>("/servers"),
    ]).then(
      ([me, groups, servers]) => {
        setContext({ me, groups, servers });
        if (managesSome(me)) void reloadReview();
      },
      (e: unknown) => setError(errorOf(e)),
    );
  }, [reloadReview]);

  useEffect(() => {
    const read = ++reads.current;
    listEntries(filtersOf(new URLSearchParams(key)), 1).then(
      (page) => {
        if (read !== reads.current) return;
        setEntries({ items: page.items, page: 1, hasMore: page.has_more });
        setError(null);
      },
      (e: unknown) => {
        if (read === reads.current) setError(errorOf(e));
      },
    );
  }, [key]);

  function more() {
    if (entries === null) return;
    const read = reads.current;
    const next = entries.page + 1;
    listEntries(filters, next).then(
      (page) => {
        if (read !== reads.current) return;
        setEntries((e) => e && { items: [...e.items, ...page.items], page: next, hasMore: page.has_more });
      },
      (e: unknown) => {
        if (read === reads.current) setError(errorOf(e));
      },
    );
  }

  const canManage = context !== null && managesSome(context.me);
  const view = viewOf(params.get("view"), canManage);
  const tabs: { view: KbView; label: string }[] = [{ view: "entries", label: "Entries" }];
  if (canManage) tabs.push({ view: "review", label: "Review queue" });
  const queued = review === null ? null : review.unreviewed.length + review.stale.length;

  return (
    <div className="space-y-6">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      <Card>
        <CardHeader>
          <CardTitle>
            <h2>Knowledge base</h2>
          </CardTitle>
          {canManage && (
            <CardAction>
              <Button asChild>
                <Link href="/knowledge-base/new">
                  <Plus aria-hidden />
                  New entry
                </Link>
              </Button>
            </CardAction>
          )}
        </CardHeader>
        <CardContent className="space-y-4">
          {context === null ? (
            <Skeleton className="h-40 w-full" />
          ) : (
            <>
              <div role="tablist" aria-label="Knowledge base" className="flex gap-1 border-b">
                {tabs.map((tab) => (
                  <button
                    key={tab.view}
                    type="button"
                    role="tab"
                    aria-selected={tab.view === view}
                    className={cn(
                      TAB,
                      tab.view === view ? "border-ring text-foreground" : "border-transparent text-muted-foreground",
                    )}
                    onClick={() => router.push(addressOf(tab.view, filters))}
                  >
                    {tab.label}
                    {tab.view === "review" && queued !== null && (
                      <Badge variant="secondary" className="ml-2">
                        {queued}
                      </Badge>
                    )}
                  </button>
                ))}
              </div>
              {view === "review" ? (
                <ReviewQueue review={review} onReload={reloadReview} />
              ) : (
                <>
                  <EntryFilters
                    filters={filters}
                    groups={context.groups}
                    servers={context.servers}
                    onChange={(f) => router.replace(addressOf("entries", f))}
                  />
                  {entries && (
                    <EntryTable
                      entries={entries.items}
                      searched={Boolean(filters.q)}
                      hasMore={entries.hasMore}
                      onMore={more}
                    />
                  )}
                </>
              )}
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
