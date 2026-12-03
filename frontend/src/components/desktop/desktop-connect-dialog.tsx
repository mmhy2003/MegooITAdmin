"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { CodeField, giveSecondFactor, isFresh } from "@/components/terminal/connect-dialog";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { getDesktopAccess } from "@/lib/desktop/accounts";
import { DESKTOP_REFUSED_TEXTS, desktopFailedText, desktopRefusedText } from "@/lib/desktop/protocol";
import type { DesktopSize } from "@/lib/desktop/session";
import type { Server } from "@/lib/servers";
import { hoursText, type DesktopAccess } from "@/lib/terminal/policy";

/** The longest reason the backend keeps. */
const MAX_REASON = 500;
/**
 * The DPI a desktop opens at. Its width and height are CSS pixels and its display is shown at scale 1, so the screen's
 * pixel ratio must not raise it: on a ratio of 2, Windows would scale to 200% and leave a workspace half the pane's size.
 */
const DPI = 96;

type Props = {
  server: Server;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Show the new tab beside the shown ones rather than alone. */
  beside?: boolean;
};

/** The size a desktop opens at: the window's content area. */
function windowSize(): DesktopSize {
  return { width: window.innerWidth, height: window.innerHeight, dpi: DPI };
}

/** Opens the desktop of `server` as one of its desktop accounts, with what the group's policy asks for. */
export function DesktopConnectDialog({ server, open, onOpenChange, beside = false }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Connect desktop on {server.name}</DialogTitle>
          <DialogDescription>Opens the desktop of {server.name} as a tab on the Sessions page.</DialogDescription>
        </DialogHeader>
        {/* Keyed by the server, and unmounted when closed, so it always reads the policy afresh. */}
        {open && <ConnectBody key={server.id} server={server} beside={beside} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function ConnectBody({ server, beside, onDone }: { server: Server; beside: boolean; onDone: () => void }) {
  const router = useRouter();
  const store = useTerminalStore();
  const [access, setAccess] = useState<DesktopAccess | null>(null);
  const [off, setOff] = useState(false);
  const [accountId, setAccountId] = useState("");
  const [reason, setReason] = useState("");
  const [code, setCode] = useState("");
  const [codeGiven, setCodeGiven] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getDesktopAccess(server.id).then(
      (found) => {
        setAccess(found);
        setAccountId(found.accounts[0]?.id ?? "");
      },
      (e: unknown) => {
        const detail = e instanceof ApiError ? e.detail : "error";
        if (detail === "desktop_off") setOff(true);
        else setError(messageFor(detail));
      },
    );
  }, [server.id]);

  if (off) return <Alert>{desktopRefusedText("desktop_off")}</Alert>;

  const account = access?.accounts.find((a) => a.id === accountId);
  const trimmed = reason.trim();
  const needsCode =
    access !== null && access.require_second_factor && !codeGiven && !isFresh(access.second_factor_fresh_until);
  const ready =
    access !== null &&
    access.hours_allow_now &&
    account !== undefined &&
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
    const result = await store.openDesktop(
      {
        serverId: server.id,
        serverName: server.name,
        protocol: access.protocol,
        accountId: account.id,
        accountLabel: account.label,
        reason: trimmed || null,
      },
      windowSize(),
      { beside },
    );
    if (result.ok) {
      onDone();
      router.push("/sessions");
      return;
    }
    setError(
      Object.hasOwn(DESKTOP_REFUSED_TEXTS, result.detail)
        ? desktopRefusedText(result.detail)
        : desktopFailedText(result.detail),
    );
    setBusy(false);
  }

  return (
    <form onSubmit={connect} className="grid gap-4">
      {error && <Alert variant="destructive">{error}</Alert>}
      {access === null ? (
        !error && <p className="text-sm text-muted-foreground">Loading…</p>
      ) : (
        <>
          <p className="flex items-center gap-2 text-sm">
            <span className="text-muted-foreground">Protocol</span>
            <Badge variant="outline">{access.protocol.toUpperCase()}</Badge>
          </p>
          <div className="space-y-2">
            <Label htmlFor="desktop-account">Account</Label>
            <Select value={accountId} onValueChange={setAccountId}>
              <SelectTrigger id="desktop-account" aria-label="Account" className="w-full font-mono">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {access.accounts.map((a) => (
                  <SelectItem key={a.id} value={a.id} className="font-mono">
                    {a.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="desktop-reason">{access.require_reason ? "Reason (required)" : "Reason (optional)"}</Label>
            <Input
              id="desktop-reason"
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
            <p className="text-muted-foreground">
              Ends after {access.idle_minutes} minutes without using the keyboard or mouse.
            </p>
            <p className="text-muted-foreground">{`Clipboard: ${access.clipboard ? "on" : "off"}`}</p>
            <p className="text-muted-foreground">{`Shared drive: ${access.drive ? "on" : "off"}`}</p>
          </div>
          {!access.hours_allow_now && <Alert>{desktopRefusedText("outside_allowed_hours")}</Alert>}
        </>
      )}
      <p className="text-sm text-muted-foreground">
        This desktop is recorded: the screen and the pointer, not the keys.
      </p>
      <div className="flex justify-end">
        <Button type="submit" disabled={busy || !ready}>
          {busy ? "Connecting…" : "Connect"}
        </Button>
      </div>
    </form>
  );
}
