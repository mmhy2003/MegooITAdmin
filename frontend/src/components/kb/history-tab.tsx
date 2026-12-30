"use client";

import { GitCompare, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";
import { WrittenBy } from "@/components/kb/state-badge";
import { VersionDiff } from "@/components/kb/version-diff";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { getVersion, type KbEntry, type KbVersion, listVersions, restoreEntry } from "@/lib/kb/api";
import { dateLabel } from "@/lib/kb/format";

/** What a refused verify or restore says; a 409 means the entry has a newer version than the one on screen. */
export function failureOf(e: unknown): string {
  if (e instanceof ApiError && e.status === 409) return "This entry changed. Reload to see the new version.";
  return messageFor(e instanceof ApiError ? e.detail : "error");
}

type Diff = { before: string; after: string } | "loading";

function without(diffs: Record<number, Diff>, number: number): Record<number, Diff> {
  const rest = { ...diffs };
  delete rest[number];
  return rest;
}

/** A version's state: who verified it, that the platform made it, or that an agent wrote it and nobody has. */
function stateOf(version: KbVersion): string {
  if (version.author_type === "platform") return "Made by the platform";
  if (version.verified_at === null) return "AI-written, unreviewed";
  return version.verified_by_name ? `Verified by ${version.verified_by_name}` : "Verified";
}

/**
 * An entry's History tab: its versions, newest first, each with Compare with previous and, for people who manage the
 * entry, Restore this version on every version but the current one.
 */
export function HistoryTab({
  entry,
  onChanged,
}: {
  entry: Pick<KbEntry, "id" | "current_version" | "can_manage">;
  onChanged: () => void;
}) {
  const [versions, setVersions] = useState<KbVersion[] | null>(null);
  const [diffs, setDiffs] = useState<Record<number, Diff>>({});
  const [restoring, setRestoring] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  // A new current version (after a restore or an edit) adds a row, so the list is read again.
  useEffect(() => {
    let live = true;
    listVersions(entry.id).then(
      (read) => live && setVersions(read),
      (e: unknown) => live && setError(failureOf(e)),
    );
    return () => {
      live = false;
    };
  }, [entry.id, entry.current_version]);

  async function compare(number: number) {
    if (diffs[number] !== undefined) {
      setDiffs((d) => without(d, number));
      return;
    }
    setDiffs((d) => ({ ...d, [number]: "loading" }));
    try {
      const [before, after] = await Promise.all([getVersion(entry.id, number - 1), getVersion(entry.id, number)]);
      setDiffs((d) => ({ ...d, [number]: { before: before.body, after: after.body } }));
    } catch (e) {
      setDiffs((d) => without(d, number));
      setError(failureOf(e));
    }
  }

  async function restore(number: number) {
    setRestoring(number);
    setError(null);
    try {
      await restoreEntry(entry.id, number, entry.current_version);
      onChanged();
    } catch (e) {
      setError(failureOf(e));
    }
    setRestoring(null);
  }

  if (versions === null) {
    return error ? <Alert variant="destructive">{error}</Alert> : <Skeleton className="h-40 w-full" />;
  }

  return (
    <div className="space-y-4">
      {error && <Alert variant="destructive">{error}</Alert>}
      <ul className="divide-y rounded-md border">
        {versions.map((version) => {
          const diff = diffs[version.number];
          return (
            <li key={version.number} aria-label={`Version ${version.number}`} className="space-y-2 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="font-semibold">Version {version.number}</span>
                  <WrittenBy by={version} />
                  <span className="text-muted-foreground">{dateLabel(version.created_at)}</span>
                  <Badge variant="outline">{stateOf(version)}</Badge>
                  {version.restored_from !== null && (
                    <span className="text-muted-foreground">restored from v{version.restored_from}</span>
                  )}
                </div>
                <div className="flex flex-wrap gap-2">
                  {version.number > 1 && (
                    <Button
                      variant="outline"
                      size="sm"
                      aria-expanded={diff !== undefined}
                      onClick={() => void compare(version.number)}
                    >
                      <GitCompare aria-hidden />
                      Compare with previous
                    </Button>
                  )}
                  {entry.can_manage && version.number !== entry.current_version && (
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={restoring !== null}
                      onClick={() => void restore(version.number)}
                    >
                      <RotateCcw aria-hidden />
                      Restore this version
                    </Button>
                  )}
                </div>
              </div>
              {diff === "loading" && <Skeleton className="h-16 w-full" />}
              {diff !== undefined && diff !== "loading" && <VersionDiff before={diff.before} after={diff.after} />}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
