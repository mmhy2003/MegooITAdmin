"use client";

import { useCallback, useEffect, useId, useState } from "react";
import { PickList } from "@/components/logs/pick-list";
import { AllowlistDialog } from "@/components/settings/allowlist-dialog";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { listingText } from "@/lib/auth/messages";
import { type FilesListing, MAX_FILES, narrow, readFiles } from "@/lib/logs/listing";

export type Allowlist = { can_manage: boolean; patterns: { id: string; pattern: string }[] };

/** An answer, for the server and round it was read for; none for those shown yet means it is being read. */
type Read = { serverId: string; round: number } & ({ state: "read"; listing: FilesListing } | { state: "failed" });

/**
 * A path on the server, checked against its group's patterns, with the server's files that match them under it and
 * the patterns' door for those who manage them. A path that is not listed can still be typed; the dialog checks it.
 */
export function FilePicker({ server, group, path, onPath, invalid, allowlist, onAllowlist, isHeld }: {
  server: { id: string; name: string };
  group: { id: string; name: string };
  path: string;
  onPath: (path: string) => void;
  invalid: boolean;
  allowlist: Allowlist | null;
  onAllowlist: (allowlist: Allowlist | null) => void;
  /** A file the view holds already: listed, but not picked. */
  isHeld: (path: string) => boolean;
}) {
  const id = useId();
  const [managing, setManaging] = useState(false);
  const [failed, setFailed] = useState(false);
  // Bumped once the patterns are read again after Manage patterns, so the files are read again too.
  const [round, setRound] = useState(0);
  const [answer, setAnswer] = useState<Read | null>(null);
  const reload = useCallback(
    () => apiFetch<Allowlist>(`/server-groups/${group.id}/log-allowlist`).then(onAllowlist, () => setFailed(true)),
    [group.id, onAllowlist],
  );
  useEffect(() => {
    void reload();
  }, [reload]);

  const patterns = allowlist?.patterns ?? [];
  const listable = patterns.length > 0;
  const serverId = server.id;
  useEffect(() => {
    if (!listable) return;
    // An answer that comes after another server was chosen, or the patterns changed, is dropped.
    let live = true;
    readFiles(serverId).then(
      (listing) => live && setAnswer({ serverId, round, state: "read", listing }),
      () => live && setAnswer({ serverId, round, state: "failed" }),
    );
    return () => {
      live = false;
    };
  }, [serverId, round, listable]);

  const read = answer !== null && answer.serverId === serverId && answer.round === round
    ? answer : { state: "reading" as const };
  let rows = null;
  let status = null;
  let unlisted = false;
  if (listable) {
    if (read.state === "reading") {
      status = <p className="text-sm text-muted-foreground">Reading the files of {server.name}…</p>;
    } else if (read.state === "failed") {
      unlisted = true;
      status = (
        <p className="text-sm text-destructive">
          The files of {server.name} could not be read. You can still type a path.
        </p>
      );
    } else if (read.listing.status !== "ok") {
      unlisted = true;
      status = <p className="text-sm text-destructive">{listingText(read.listing.status)} You can still type a path.</p>;
    } else {
      const { files, truncated } = read.listing;
      rows = narrow(files, path, (f) => [f]).map((f) => {
        const held = isHeld(f);
        return { value: f, disabled: held, note: held ? "In the view" : undefined };
      });
      status = (
        <p className="text-sm text-muted-foreground">
          {truncated
            ? `${rows.length} of the first ${MAX_FILES.toLocaleString("en-US")}. ${server.name} has more: `
              + "type the path of one that is not listed."
            : `${rows.length} of ${files.length} files`}
        </p>
      );
    }
  }

  // A pattern without a wildcard names one file: offered while the path typed is the start of it, when the files
  // could not be listed.
  const offered = !unlisted || path === "" ? [] : patterns.filter((p) => !/[*?]/.test(p.pattern) &&
    p.pattern !== path && p.pattern.startsWith(path));

  return (
    <div className="grid gap-2">
      <PickList id={`${id}-path`} label="Path" placeholder="/var/log/syslog" value={path} onChange={onPath}
        invalid={invalid} rows={rows} status={status} />
      {offered.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {offered.map((p) => (
            <Button key={p.id} size="xs" variant="outline" className="font-mono" onClick={() => onPath(p.pattern)}>
              {p.pattern}
            </Button>
          ))}
        </div>
      )}
      {failed && <p className="text-sm text-destructive">The group&apos;s patterns could not be read.</p>}
      {allowlist && (
        <div className="grid gap-1">
          <div className="flex items-center justify-between gap-2">
            <span id={`${id}-patterns`} className="text-sm text-muted-foreground">Patterns of {group.name}</span>
            {allowlist.can_manage && (
              <Button size="xs" variant="outline" onClick={() => setManaging(true)}>Manage patterns</Button>
            )}
          </div>
          {patterns.length > 0 ? (
            <ul aria-labelledby={`${id}-patterns`} className="font-mono text-sm break-all text-muted-foreground">
              {patterns.map((p) => <li key={p.id}>{p.pattern}</li>)}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">This group has no patterns yet.</p>
          )}
        </div>
      )}
      <AllowlistDialog group={group} open={managing} onOpenChange={(next) => {
        setManaging(next);
        if (!next) void reload().then(() => setRound((r) => r + 1));
      }} />
    </div>
  );
}
