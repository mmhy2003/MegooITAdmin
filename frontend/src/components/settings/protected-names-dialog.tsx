"use client";

import { Trash2 } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { addName, checkName, listNames, removeName, type ProtectedNames } from "@/lib/processes/protected";

type Group = { id: string; name: string };

type Props = {
  group: Group | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
};

function errorText(e: unknown): string {
  const detail = e instanceof ApiError ? e.detail : "error";
  switch (detail) {
    case "too_many_names":
      return "A group keeps at most 50 protected names.";
    case "name_exists":
      return "This name is protected already.";
    default:
      return messageFor(detail);
  }
}

/** Lists the protected process names of `group`; the Owner and the group's Admins add and remove them. */
export function ProtectedNamesDialog({ group, open, onOpenChange }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the group, and unmounted when closed, so it always reads the group's names afresh. */}
        {group && <ProtectedNamesBody key={group.id} group={group} />}
      </DialogContent>
    </Dialog>
  );
}

function ProtectedNamesBody({ group }: { group: Group }) {
  const [list, setList] = useState<ProtectedNames | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(
    () => listNames(group.id).then(setList, (e: unknown) => setError(errorText(e))),
    [group.id],
  );

  useEffect(() => {
    void reload();
  }, [reload]);

  async function change(request: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await request();
      await reload();
      setBusy(false);
      return true;
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
      return false;
    }
  }

  async function add(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const value = name.trim();
    if (!checkName(value)) {
      setError("A name is 1 to 15 characters, without spaces or /.");
      return;
    }
    if (await change(() => addName(group.id, value))) setName("");
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Protected names of {group.name}</DialogTitle>
        <DialogDescription>
          A name matches the Name column exactly. Linux keeps 15 characters of a name, so postgres protects PostgreSQL
          and postgresql protects nothing.
        </DialogDescription>
      </DialogHeader>
      <div className="grid gap-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        {list &&
          (list.names.length ? (
            <ul aria-label="Protected names" className="divide-y rounded-md border">
              {list.names.map((n) => (
                <li key={n.id} className="flex items-center justify-between gap-2 px-3 py-1">
                  <span className="font-mono text-sm break-all">{n.name}</span>
                  {list.can_manage && (
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label={`Remove ${n.name}`}
                      disabled={busy}
                      onClick={() => void change(() => removeName(group.id, n.id))}
                    >
                      <Trash2 aria-hidden />
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">This group has no protected names yet.</p>
          ))}
        {list?.can_manage && (
          <form onSubmit={add} className="flex items-end gap-2">
            <div className="flex-1 space-y-2">
              <Label htmlFor="protected-name">Name</Label>
              <Input
                id="protected-name"
                required
                maxLength={15}
                placeholder="postgres"
                className="font-mono"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </div>
            <Button type="submit" disabled={busy}>
              Add
            </Button>
          </form>
        )}
      </div>
    </>
  );
}
