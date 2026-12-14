"use client";

import { useId, useState, type FormEvent } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import {
  createSavedView, MAX_VIEW_NAME, updateSavedView, type SavedView, type SavedViewBody,
} from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";

/** What the page shows: its view and its filters as a saved view keeps them. */
export type Shown = Pick<SavedViewBody, "view" | "filters">;

type Props = {
  /** The view to rename or share; null saves `shown` as a new view. */
  view: SavedView | null;
  shown: Shown;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: (saved: SavedView) => void;
};

/** Saves the filters shown as a new view, or renames or shares a saved one without changing what it shows. */
export function SaveViewDialog({ view, shown, open, onOpenChange, onSaved }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the view, and unmounted when closed, so the form always starts from the saved view. */}
        <SaveViewForm key={view?.id ?? "new"} view={view} shown={shown} onSaved={onSaved} />
      </DialogContent>
    </Dialog>
  );
}

function SaveViewForm({ view, shown, onSaved }: { view: SavedView | null; shown: Shown;
  onSaved: (saved: SavedView) => void }) {
  const id = useId();
  const [name, setName] = useState(view?.name ?? "");
  const [shared, setShared] = useState(view?.shared ?? false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const trimmed = name.trim();
    if (trimmed === "") {
      setError("Give the view a name.");
      return;
    }
    if (trimmed.length > MAX_VIEW_NAME) {
      setError(`A name has at most ${MAX_VIEW_NAME} characters.`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      onSaved(view
        ? await updateSavedView(view.id, { name: trimmed, shared, view: view.view, filters: view.filters })
        : await createSavedView({ name: trimmed, shared, ...shown }));
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{view ? `Rename or share ${view.name}` : "Save as a new view"}</DialogTitle>
        <DialogDescription>
          {view ? "What the view shows stays as it was saved." : "A view keeps the view and its filters."}
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        <div className="space-y-2">
          <Label htmlFor={`${id}-name`}>Name</Label>
          <Input id={`${id}-name`} required value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="space-y-2">
          <div className="flex items-center gap-2">
            <Checkbox id={`${id}-shared`} aria-describedby={`${id}-shared-hint`} checked={shared}
              onCheckedChange={(on) => setShared(on === true)} />
            <Label htmlFor={`${id}-shared`} className="font-normal">Shared</Label>
          </div>
          <p id={`${id}-shared-hint`} className="text-sm text-muted-foreground">
            Everyone who opens the Audit page sees it, and each still sees only the events they may see.
          </p>
        </div>
        <DialogFooter>
          <Button type="submit" disabled={busy}>{view ? "Save" : "Save view"}</Button>
        </DialogFooter>
      </form>
    </>
  );
}
