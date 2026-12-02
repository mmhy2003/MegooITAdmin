"use client";

import { useState, type FormEvent } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import {
  accountErrorText,
  addDesktopAccount,
  changeDesktopAccount,
  type DesktopAccount,
  type DesktopAccountPatch,
} from "@/lib/desktop/accounts";

/** The longest user name, domain and password the backend keeps. */
const MAX_USERNAME = 104;
const MAX_DOMAIN = 64;
const MAX_PASSWORD = 256;

type Props = {
  serverId: string;
  /** RDP needs a user name and may have a domain; VNC may have a user name only. */
  protocol: "rdp" | "vnc";
  /** The account to change, or null to add one. */
  account: DesktopAccount | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: (account: DesktopAccount) => void;
};

/** Adds a desktop account to a server, or changes `account`. A password is never shown: one goes in, none out. */
export function DesktopAccountDialog({ serverId, protocol, account, open, onOpenChange, onSaved }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the account, and unmounted when closed, so a typed password never lingers. */}
        <AccountForm
          key={account?.id ?? "new"}
          serverId={serverId}
          protocol={protocol}
          account={account}
          onSaved={onSaved}
        />
      </DialogContent>
    </Dialog>
  );
}

type FormProps = Pick<Props, "serverId" | "protocol" | "account" | "onSaved">;

/** null for an empty field, as the API takes "none". */
function valueOf(raw: string): string | null {
  const value = raw.trim();
  return value === "" ? null : value;
}

function AccountForm({ serverId, protocol, account, onSaved }: FormProps) {
  const [username, setUsername] = useState(account?.username ?? "");
  const [domain, setDomain] = useState(account?.domain ?? "");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rdp = protocol === "rdp";
  const name = valueOf(username);
  const domainValue = rdp ? valueOf(domain) : null;

  const backslash = (name ?? "").includes("\\") || (domainValue ?? "").includes("\\");
  const mismatch = confirm !== "" && password !== confirm;
  const missing = (rdp && name === null) || (account === null && password === "") || password !== confirm;
  const patch: DesktopAccountPatch = {};
  if (account !== null) {
    if (name !== account.username) patch.username = name;
    if (domainValue !== account.domain) patch.domain = domainValue;
    if (password !== "") patch.password = password;
  }
  const unchanged = account !== null && Object.keys(patch).length === 0;

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSaved(
        account === null
          ? await addDesktopAccount(serverId, { username: name, domain: domainValue, password })
          : await changeDesktopAccount(serverId, account.id, patch),
      );
    } catch (e) {
      setError(accountErrorText(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{account ? `Change ${account.label}` : "Add a desktop account"}</DialogTitle>
        <DialogDescription>
          {rdp
            ? "The Windows account the platform signs in as when a desktop opens."
            : "The password the VNC server asks for, and its user name when it asks for one."}
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2">
            <Label htmlFor="desktop-account-username">User name</Label>
            <Input
              id="desktop-account-username"
              required={rdp}
              maxLength={MAX_USERNAME}
              autoComplete="off"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </div>
          {rdp && (
            <div className="space-y-2">
              <Label htmlFor="desktop-account-domain">Domain</Label>
              <Input
                id="desktop-account-domain"
                maxLength={MAX_DOMAIN}
                autoComplete="off"
                placeholder="Optional"
                value={domain}
                onChange={(e) => setDomain(e.target.value)}
              />
            </div>
          )}
        </div>
        {backslash && (
          <p className="text-sm text-destructive">Put the domain in its own field: a user name has no \.</p>
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2">
            <Label htmlFor="desktop-account-password">Password</Label>
            <Input
              id="desktop-account-password"
              type="password"
              required={account === null}
              maxLength={MAX_PASSWORD}
              autoComplete="new-password"
              aria-describedby={account ? "desktop-account-password-hint" : undefined}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="desktop-account-confirm">Confirm password</Label>
            <Input
              id="desktop-account-confirm"
              type="password"
              required={account === null}
              maxLength={MAX_PASSWORD}
              autoComplete="new-password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
            />
          </div>
        </div>
        {account && (
          <p id="desktop-account-password-hint" className="text-sm text-muted-foreground">
            Empty: the password stays as it is.
          </p>
        )}
        {mismatch && <p className="text-sm text-destructive">The passwords do not match.</p>}
        <DialogFooter>
          <Button type="submit" disabled={busy || missing || backslash || unchanged}>
            {account ? "Save" : "Add account"}
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
