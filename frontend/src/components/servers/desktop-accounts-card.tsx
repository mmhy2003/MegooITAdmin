"use client";

import { Plus } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { formatTime } from "@/components/profile/profile-page";
import { DesktopAccountDialog } from "@/components/servers/desktop-account-dialog";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import {
  accountErrorText,
  listDesktopAccounts,
  MAX_DESKTOP_ACCOUNTS,
  removeDesktopAccount,
  type DesktopAccount,
} from "@/lib/desktop/accounts";

type Props = {
  serverId: string;
  protocol: "rdp" | "vnc";
  /** An account was added, changed or removed: the page reads the server again. */
  onChanged: () => void;
};

/** What the dialog is doing: adding, changing an account, or nothing. */
type Editing = { account: DesktopAccount | null } | null;

/**
 * A server's desktop accounts, for its Owner or its group's Admin: the accounts a desktop signs in as, with Add,
 * Change and Remove. The passwords stay sealed in the backend and never come back.
 */
export function DesktopAccountsCard({ serverId, protocol, onChanged }: Props) {
  const [accounts, setAccounts] = useState<DesktopAccount[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<Editing>(null);
  const [removing, setRemoving] = useState<DesktopAccount | null>(null);

  const load = useCallback(() => {
    listDesktopAccounts(serverId).then(
      (found) => {
        setAccounts(found);
        setError(null);
      },
      (e: unknown) => setError(messageFor(e instanceof ApiError ? e.detail : "error")),
    );
  }, [serverId]);

  useEffect(() => {
    load();
  }, [load]);

  function changed() {
    setEditing(null);
    setRemoving(null);
    load();
    onChanged();
  }

  const full = accounts !== null && accounts.length >= MAX_DESKTOP_ACCOUNTS;

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between gap-4">
        <CardTitle>
          <h3>Desktop accounts</h3>
        </CardTitle>
        <Button
          size="sm"
          variant="outline"
          disabled={accounts === null || full}
          onClick={() => setEditing({ account: null })}
        >
          <Plus aria-hidden />
          Add account
        </Button>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {error && <Alert variant="destructive">{error}</Alert>}
        {accounts !== null && accounts.length === 0 && (
          <p className="text-muted-foreground">No desktop accounts: desktops are off for this server.</p>
        )}
        {accounts !== null && accounts.length > 0 && (
          <ul className="divide-y rounded-lg border">
            {accounts.map((account) => (
              <li key={account.id} className="flex flex-wrap items-center justify-between gap-3 p-3">
                <div className="space-y-1">
                  <span className="block font-mono break-all">{account.label}</span>
                  <span className="flex flex-wrap gap-x-3 text-muted-foreground">
                    <span>Added {formatTime(account.created_at)}</span>
                    {account.updated_at !== account.created_at && <span>Changed {formatTime(account.updated_at)}</span>}
                    <span>Password set</span>
                  </span>
                </div>
                <div className="flex gap-2">
                  <Button size="sm" variant="outline" onClick={() => setEditing({ account })}>
                    Change
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => setRemoving(account)}>
                    Remove
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
        {full && <p className="text-muted-foreground">{accountErrorText("too_many_accounts")}</p>}
        <p className="text-muted-foreground">
          Passwords are kept sealed by MegooITAdmin until the vault exists; no one can read them back.
        </p>
        <p className="text-muted-foreground">
          If a desktop fails because a password cannot be read, set it again: the platform&apos;s secret key changed.
        </p>
      </CardContent>
      <DesktopAccountDialog
        serverId={serverId}
        protocol={protocol}
        account={editing?.account ?? null}
        open={editing !== null}
        onOpenChange={(open) => !open && setEditing(null)}
        onSaved={changed}
      />
      <Dialog open={removing !== null} onOpenChange={(open) => !open && setRemoving(null)}>
        <DialogContent>
          {removing && <RemoveConfirm key={removing.id} serverId={serverId} account={removing} onRemoved={changed} />}
        </DialogContent>
      </Dialog>
    </Card>
  );
}

function RemoveConfirm({
  serverId,
  account,
  onRemoved,
}: {
  serverId: string;
  account: DesktopAccount;
  onRemoved: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await removeDesktopAccount(serverId, account.id);
      onRemoved();
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Remove {account.label}?</DialogTitle>
        <DialogDescription>Desktops can no longer open as this account. Its password is deleted.</DialogDescription>
      </DialogHeader>
      {error && <Alert variant="destructive">{error}</Alert>}
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline">Cancel</Button>
        </DialogClose>
        <Button variant="destructive" disabled={busy} onClick={remove}>
          Remove account
        </Button>
      </DialogFooter>
    </>
  );
}
