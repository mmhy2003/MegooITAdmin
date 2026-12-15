"use client";

import { BookmarkIcon } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { DeleteViewDialog } from "@/components/audit/delete-view-dialog";
import { SaveViewDialog, type Shown } from "@/components/audit/save-view-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ApiError } from "@/lib/api";
import { listSavedViews, updateSavedView, type SavableView, type SavedView } from "@/lib/audit/api";
import { type AuditFilters, addressOf, filtersFrom, sameFilters, savedFilters } from "@/lib/audit/filters";
import { messageFor } from "@/lib/auth/messages";

/** What the Views menu has open: saving as a new view, renaming or sharing the current one, or deleting it. */
type Editing = "new" | "edit" | "delete" | null;

/**
 * The saved views: the person's own and the shared ones, to open one, and what can be done with the view that is
 * open. "Save" shows only while the open view differs and the person may change it; others save as a new view.
 */
export function ViewsMenu({ views, failed = false, current, changed, onOpen, onSave, onSaveAs, onEdit, onDelete }: {
  views: SavedView[];
  /** The views could not be read: the list says so, rather than that there are none. */
  failed?: boolean;
  current: SavedView | null;
  changed: boolean;
  onOpen: (view: SavedView) => void;
  onSave: () => void;
  onSaveAs: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const mine = views.filter((v) => v.is_mine);
  const shared = views.filter((v) => !v.is_mine);
  const editable = current !== null && current.can_edit;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline">
          <BookmarkIcon />
          Views
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="max-h-96 overflow-y-auto">
        {mine.length > 0 && (
          <DropdownMenuGroup>
            <DropdownMenuLabel>My views</DropdownMenuLabel>
            {mine.map((v) => (
              <DropdownMenuItem key={v.id} onSelect={() => onOpen(v)}>{v.name}</DropdownMenuItem>
            ))}
          </DropdownMenuGroup>
        )}
        {shared.length > 0 && (
          <DropdownMenuGroup>
            <DropdownMenuLabel>Shared views</DropdownMenuLabel>
            {shared.map((v) => (
              <DropdownMenuItem key={v.id} onSelect={() => onOpen(v)}>
                <span className="min-w-0 flex-1 truncate">{v.name}</span>{" "}
                <span className="text-xs text-muted-foreground">{v.owner_name}</span>
              </DropdownMenuItem>
            ))}
          </DropdownMenuGroup>
        )}
        {failed ? (
          <DropdownMenuLabel className="font-normal text-destructive">
            The saved views could not be read.
          </DropdownMenuLabel>
        ) : (
          views.length === 0 && <DropdownMenuLabel className="font-normal">No saved views yet.</DropdownMenuLabel>
        )}
        <DropdownMenuSeparator />
        {editable && changed && <DropdownMenuItem onSelect={onSave}>Save</DropdownMenuItem>}
        <DropdownMenuItem onSelect={onSaveAs}>Save as a new view</DropdownMenuItem>
        {editable && (
          <>
            <DropdownMenuItem onSelect={onEdit}>Rename or share…</DropdownMenuItem>
            <DropdownMenuItem variant="destructive" onSelect={onDelete}>Delete…</DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * The Views menu of the Audit page, for the view shown and its filters. The address's `saved` names the view they
 * came from, and a "Changed" badge shows once the filters differ from it; it is dropped once that view is no longer
 * listed. The views are read once; what is saved or deleted here updates the list in place.
 */
export function SavedViewsMenu({ view, filters }: { view: SavableView; filters: AuditFilters }) {
  const router = useRouter();
  const address = useSearchParams().toString();
  const saved = new URLSearchParams(address).get("saved") || null;
  const [views, setViews] = useState<SavedView[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<Editing>(null);

  useEffect(() => {
    listSavedViews().then(setViews, () => setFailed(true));
  }, []);

  const current = (saved !== null && views?.find((v) => v.id === saved)) || null;
  const changed = current !== null && !sameFilters(filtersFrom(new URLSearchParams(current.filters)), filters);
  /** The outcome is a filter of the Approvals view alone. */
  const shown: Shown = { view, filters: savedFilters(view === "approvals" ? filters : { ...filters, outcome: null }) };

  const link = useCallback(
    (id: string | null) => {
      const target = new URLSearchParams(address);
      if (id === null) target.delete("saved");
      else target.set("saved", id);
      router.replace(`/audit?${target}`, { scroll: false });
    },
    [address, router],
  );

  // A view deleted, unshared or out of reach since: the address keeps its filters, without the link to it.
  const lost = views !== null && saved !== null && current === null;
  useEffect(() => {
    if (lost) link(null);
  }, [lost, link]);

  function open(v: SavedView) {
    const target = new URLSearchParams({ view: v.view, saved: v.id });
    for (const [key, value] of addressOf(filtersFrom(new URLSearchParams(v.filters)))) target.set(key, value);
    router.replace(`/audit?${target}`, { scroll: false });
  }

  function keep(next: SavedView) {
    setViews((prev) => [...(prev ?? []).filter((v) => v.id !== next.id), next]);
  }

  async function save() {
    if (!current) return;
    setError(null);
    try {
      keep(await updateSavedView(current.id, { name: current.name, shared: current.shared, ...shown }));
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "error");
    }
  }

  function savedFromDialog(next: SavedView) {
    keep(next);
    if (editing === "new") link(next.id);
    setEditing(null);
  }

  return (
    <div className="flex items-center gap-2">
      <ViewsMenu views={views ?? []} failed={failed} current={current} changed={changed} onOpen={open}
        onSave={save} onSaveAs={() => setEditing("new")} onEdit={() => setEditing("edit")}
        onDelete={() => setEditing("delete")} />
      {current && <span className="max-w-48 truncate text-sm font-medium">{current.name}</span>}
      {changed && <Badge variant="outline">Changed</Badge>}
      {error && <p role="alert" className="text-sm text-destructive">{messageFor(error)}</p>}
      <SaveViewDialog view={editing === "edit" ? current : null} shown={shown}
        open={editing === "new" || (editing === "edit" && current !== null)}
        onOpenChange={(isOpen) => !isOpen && setEditing(null)} onSaved={savedFromDialog} />
      {/* Once deleted, the view leaves the list, and the address loses its link to it with it. */}
      <DeleteViewDialog view={current} open={editing === "delete"}
        onOpenChange={(isOpen) => !isOpen && setEditing(null)}
        onDeleted={() => {
          setViews((prev) => (prev ?? []).filter((v) => v.id !== current?.id));
          setEditing(null);
        }} />
    </div>
  );
}
