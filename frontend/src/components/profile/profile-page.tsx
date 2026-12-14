"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { EventTimeline } from "@/components/audit/event-timeline";
import { AuthenticatorDialog } from "@/components/profile/authenticator-dialog";
import { PasswordDialog } from "@/components/profile/password-dialog";
import { RecoveryCodesDialog } from "@/components/profile/recovery-codes-dialog";
import { SessionsCard } from "@/components/profile/sessions-card";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { type GrantOut, PERMISSION_LABELS, PERMISSIONS, ROLE_LABELS } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import type { SessionUser } from "@/lib/auth/gate";
import { messageFor } from "@/lib/auth/messages";
import { cn } from "@/lib/utils";

/** What `GET /api/auth/me` answers. */
export type Me = {
  user: SessionUser;
  password_changed_at: string;
  totp_confirmed_at: string | null;
  recovery_codes_left: number;
  grants: GrantOut[];
};

const TAB = "-mb-px border-b-2 px-3 py-2 text-sm font-medium";

const TABS = [
  { tab: "profile", label: "Profile" },
  { tab: "audit", label: "Audit" },
] as const;

const TIME_FORMAT = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short" });

/** A time from the API, for people. */
export function formatTime(iso: string): string {
  return TIME_FORMAT.format(new Date(iso));
}

/** The labels of the switches `grant` has on, or "No grants". */
function switchesOn(grant: GrantOut): string {
  const on = PERMISSIONS.filter((p) => grant[p]).map((p) => PERMISSION_LABELS[p]);
  return on.length > 0 ? on.join(", ") : "No grants";
}

/** What a person may do: their platform role, or their role and switches in each group. */
function AccessList({ me }: { me: Me }) {
  const role = me.user.platform_role;
  if (role === "owner" || role === "auditor") {
    return (
      <div className="flex items-center gap-2 text-sm">
        <Badge>{ROLE_LABELS[role]}</Badge>
        <span>{role === "owner" ? "Runs the platform." : "Reads every group. Holds none of the grants."}</span>
      </div>
    );
  }
  if (me.grants.length === 0) {
    return <p className="text-sm text-muted-foreground">No access yet. Ask the Owner of this installation.</p>;
  }
  return (
    <ul className="space-y-2 text-sm">
      {me.grants.map((g) => (
        <li key={g.group_id}>
          <p className="font-medium">{`${ROLE_LABELS[g.role]} in ${g.group_name}`}</p>
          <p className="text-muted-foreground">{switchesOn(g)}</p>
        </li>
      ))}
    </ul>
  );
}

/**
 * The Profile and security page: the account, its password and its second factor on Profile, and one's own activity
 * on Audit (`?tab=audit`).
 */
export function ProfilePage() {
  const router = useRouter();
  const audit = useSearchParams().get("tab") === "audit";
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [passwordOpen, setPasswordOpen] = useState(false);
  const [authenticatorOpen, setAuthenticatorOpen] = useState(false);
  const [codesOpen, setCodesOpen] = useState(false);

  const reload = useCallback(
    () =>
      apiFetch<Me>("/auth/me").then(
        (body) => {
          setMe(body);
          setError(null);
        },
        (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
      ),
    [],
  );

  useEffect(() => {
    void reload();
  }, [reload]);

  function passwordChanged() {
    setPasswordOpen(false);
    setNotice("Password changed. Your other sessions were signed out.");
    void reload();
  }

  function authenticatorReplaced() {
    setAuthenticatorOpen(false);
    setNotice("Authenticator replaced. Your other sessions were signed out.");
    void reload();
  }

  return (
    <div className="space-y-6">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      {notice && <Alert>{notice}</Alert>}
      <div role="tablist" aria-label="Profile" className="flex gap-1 border-b">
        {TABS.map(({ tab, label }) => {
          const selected = (tab === "audit") === audit;
          return (
            <button
              key={tab}
              type="button"
              role="tab"
              aria-selected={selected}
              className={cn(TAB, selected ? "border-ring text-foreground" : "border-transparent text-muted-foreground")}
              onClick={() => router.replace(tab === "audit" ? "/profile?tab=audit" : "/profile", { scroll: false })}
            >
              {label}
            </button>
          );
        })}
      </div>
      {me && audit && (
        <EventTimeline
          basePath="/profile"
          baseQuery={{ tab: "audit" }}
          fixed={{ person: me.user.id }}
          reader={{ role: me.user.platform_role, userId: me.user.id }}
        />
      )}
      {me && !audit && (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle>
                <h2>Account</h2>
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="space-y-1">
                <p className="font-medium">{me.user.name}</p>
                <p className="text-sm text-muted-foreground">{me.user.email}</p>
              </div>
              <div className="space-y-2">
                <h3 className="text-sm font-semibold">Access</h3>
                <AccessList me={me} />
              </div>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>
                <h2>Password</h2>
              </CardTitle>
              <CardDescription>Last changed {formatTime(me.password_changed_at)}</CardDescription>
            </CardHeader>
            <CardContent>
              <Button variant="outline" onClick={() => setPasswordOpen(true)}>
                Change password
              </Button>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>
                <h2>Two-step verification</h2>
              </CardTitle>
              {me.totp_confirmed_at && (
                <CardDescription>Authenticator app added {formatTime(me.totp_confirmed_at)}</CardDescription>
              )}
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm">{me.recovery_codes_left} of 10 recovery codes left</p>
              <div className="flex flex-wrap gap-2">
                <Button variant="outline" onClick={() => setAuthenticatorOpen(true)}>
                  Replace authenticator
                </Button>
                <Button variant="outline" onClick={() => setCodesOpen(true)}>
                  New recovery codes
                </Button>
              </div>
            </CardContent>
          </Card>
          <SessionsCard />
        </div>
      )}
      <PasswordDialog open={passwordOpen} onOpenChange={setPasswordOpen} onChanged={passwordChanged} />
      <AuthenticatorDialog
        open={authenticatorOpen}
        onOpenChange={setAuthenticatorOpen}
        onReplaced={authenticatorReplaced}
      />
      <RecoveryCodesDialog open={codesOpen} onOpenChange={setCodesOpen} onCreated={() => void reload()} />
    </div>
  );
}
