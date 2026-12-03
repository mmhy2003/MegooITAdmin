"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import type { Server } from "@/lib/servers";
import { hoursText, type TerminalAccess } from "@/lib/terminal/policy";
import { failedText, REFUSED_TEXTS, refusedText } from "@/lib/terminal/protocol";

/** The longest reason the backend keeps. */
const MAX_REASON = 500;

type Props = {
  server: Server;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Show the new tab beside the shown ones rather than alone. */
  beside?: boolean;
};

/** Opens a terminal on `server` as one of its accounts, with what the group's policy asks for, then goes to Sessions. */
export function ConnectDialog({ server, open, onOpenChange, beside = false }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Connect to {server.name}</DialogTitle>
          <DialogDescription>Opens a terminal on {server.name} in this browser tab.</DialogDescription>
        </DialogHeader>
        {/* Keyed by the server, and unmounted when closed, so it always reads the policy afresh. */}
        {open && <ConnectBody key={server.id} server={server} beside={beside} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

/** Whether a code given earlier still covers the group. */
export function isFresh(until: string | null): boolean {
  return until !== null && Date.parse(until) > Date.now();
}

/** Give the group an authenticator code; it then covers the group's sessions for 10 minutes in this browser. */
export async function giveSecondFactor(groupId: string, code: string): Promise<void> {
  await apiFetch(`/server-groups/${groupId}/second-factor`, { method: "POST", body: { code: code.trim() } });
}

/** The authenticator code field of a connect dialog. */
export function CodeField({
  groupName,
  value,
  onChange,
}: {
  groupName: string;
  value: string;
  onChange: (code: string) => void;
}) {
  return (
    <div className="space-y-2">
      <Label htmlFor="connect-code">Authenticator code</Label>
      <Input
        id="connect-code"
        inputMode="numeric"
        autoComplete="one-time-code"
        required
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      <p className="text-sm text-muted-foreground">The code covers {groupName} for 10 minutes in this browser.</p>
    </div>
  );
}

function ConnectBody({ server, beside, onDone }: { server: Server; beside: boolean; onDone: () => void }) {
  const router = useRouter();
  const store = useTerminalStore();
  const [access, setAccess] = useState<TerminalAccess | null>(null);
  const [account, setAccount] = useState("");
  const [reason, setReason] = useState("");
  const [code, setCode] = useState("");
  const [codeGiven, setCodeGiven] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<TerminalAccess>(`/servers/${server.id}/terminal-access`).then(
      (found) => {
        setAccess(found);
        setAccount(found.accounts[0] ?? "");
      },
      (e: unknown) => setError(messageFor(e instanceof ApiError ? e.detail : "error")),
    );
  }, [server.id]);

  const trimmed = reason.trim();
  const needsCode = access !== null && access.require_second_factor && !codeGiven && !isFresh(access.second_factor_fresh_until);
  const ready =
    access !== null &&
    access.hours_allow_now &&
    account !== "" &&
    (!access.require_reason || trimmed !== "") &&
    (!needsCode || code.trim() !== "");

  async function connect(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    if (needsCode) {
      try {
        await giveSecondFactor(server.group_id, code);
        setCodeGiven(true);
      } catch (e) {
        setError(messageFor(e instanceof ApiError ? e.detail : "error"));
        setBusy(false);
        return;
      }
    }
    const result = await store.open(
      { serverId: server.id, serverName: server.name, account, reason: trimmed || null },
      { beside },
    );
    if (result.ok) {
      onDone();
      router.push("/sessions");
      return;
    }
    setError(Object.hasOwn(REFUSED_TEXTS, result.detail) ? refusedText(result.detail) : failedText(result.detail));
    setBusy(false);
  }

  return (
    <form onSubmit={connect} className="grid gap-4">
      {error && <Alert variant="destructive">{error}</Alert>}
      {access === null ? (
        !error && <p className="text-sm text-muted-foreground">Loading…</p>
      ) : (
        <>
          <div className="space-y-2">
            <Label htmlFor="connect-account">Account</Label>
            <Select value={account} onValueChange={setAccount}>
              <SelectTrigger id="connect-account" aria-label="Account" className="w-full font-mono">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {access.accounts.map((name) => (
                  <SelectItem key={name} value={name} className="font-mono">
                    {name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="connect-reason">{access.require_reason ? "Reason (required)" : "Reason (optional)"}</Label>
            <Input
              id="connect-reason"
              maxLength={MAX_REASON}
              required={access.require_reason}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </div>
          {needsCode && <CodeField groupName={server.group_name} value={code} onChange={setCode} />}
          <div className="space-y-1 text-sm">
            <p>
              Allowed hours: {hoursText(access.hours)}
              {access.local_time !== null && ` · now ${access.local_time}`}
            </p>
            <p className="text-muted-foreground">Ends after {access.idle_minutes} minutes without typing.</p>
          </div>
          {!access.hours_allow_now && <Alert>{refusedText("outside_allowed_hours")}</Alert>}
        </>
      )}
      <p className="text-sm text-muted-foreground">This session is recorded, with what you type.</p>
      <div className="flex justify-end">
        <Button type="submit" disabled={busy || !ready}>
          {busy ? "Connecting…" : "Connect"}
        </Button>
      </div>
    </form>
  );
}
