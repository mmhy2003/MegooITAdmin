"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { DesktopPlayer } from "@/components/audit/desktop-player";
import { DesktopWatchPane } from "@/components/audit/desktop-watch-pane";
import { EndSessionDialog } from "@/components/audit/end-session-dialog";
import { FileActions } from "@/components/audit/file-actions";
import { RECORDING_TEXTS, RecordingPlayer } from "@/components/audit/recording-player";
import { WatchPane } from "@/components/audit/watch-pane";
import { PlaceholderPage } from "@/components/placeholder-page";
import { formatTime, type Me } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import type { PlatformRole } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { loadPlayer, type PlayerFactory } from "@/lib/desktop/replay";
import type { GuacClientFactory } from "@/lib/desktop/session";
import { endReasonLabel, getSession, PROTOCOL_LABELS, type RemoteSession } from "@/lib/remote-sessions";
import { createViewXterm, type ViewTerminalFactory } from "@/lib/terminal/xterm";

function BackLink() {
  return (
    <Button variant="outline" asChild>
      <Link href="/audit?view=sessions">Back to sessions</Link>
    </Button>
  );
}

/**
 * Where a replay starts for `?at=`: ms from the session's start, never before it nor after its end. Time zero of a
 * desktop recording is only near the start. Undefined without a readable `at`.
 */
function startAtOf(session: RemoteSession, at: string | null): number | undefined {
  const ms = at === null ? NaN : Date.parse(at) - Date.parse(session.started_at);
  if (Number.isNaN(ms)) return undefined;
  const duration = session.ended_at === null ? NaN : Date.parse(session.ended_at) - Date.parse(session.started_at);
  return Math.max(0, Number.isNaN(duration) ? ms : Math.min(ms, duration));
}

/**
 * `/audit/sessions/[sessionId]`, where every event of a session links: its facts, then the watch of a live session
 * for an Owner (a terminal's or a desktop's, which has its own End session button), or the replay of an ended one (a terminal's or a desktop's player, by its protocol), and its file
 * actions. Only Owners and Auditors read sessions; anyone else gets the placeholder. `?at=` starts the replay there.
 */
export function SessionPage({
  sessionId,
  createTerminal = createViewXterm,
  createPlayer = loadPlayer,
  createGuacClient,
}: {
  sessionId: string;
  createTerminal?: ViewTerminalFactory;
  createPlayer?: PlayerFactory;
  createGuacClient?: GuacClientFactory;
}) {
  const at = useSearchParams().get("at");
  // `undefined` while /auth/me is read; `null` for a person with no platform role.
  const [role, setRole] = useState<PlatformRole | null | undefined>(undefined);
  const [session, setSession] = useState<RemoteSession | null>(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ending, setEnding] = useState(false);

  const reload = useCallback(() => {
    getSession(sessionId).then(
      (answer) => {
        setSession(answer);
        setError(null);
      },
      (e: unknown) => {
        if (e instanceof ApiError && e.status === 404) setMissing(true);
        else setError(e instanceof ApiError ? e.detail : "error");
      },
    );
  }, [sessionId]);

  useEffect(() => {
    apiFetch<Me>("/auth/me").then(
      (me) => {
        setRole(me.user.platform_role);
        if (me.user.platform_role !== null) reload();
      },
      (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
    );
  }, [reload]);

  function ended() {
    setEnding(false);
    reload();
  }

  if (role === null) return <PlaceholderPage href="/audit" />;
  if (missing) {
    return (
      <Card>
        <CardContent className="space-y-4">
          <p>This session does not exist.</p>
          <BackLink />
        </CardContent>
      </Card>
    );
  }
  if (error && session === null) return <Alert variant="destructive">{messageFor(error)}</Alert>;
  if (role === undefined || session === null) return <Skeleton className="h-40 w-full" />;

  const live = session.ended_at === null;
  const owner = role === "owner";
  const desktop = session.protocol !== "ssh";
  const startAt = startAtOf(session, at);
  return (
    <div className="space-y-6">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h2 className="text-xl font-semibold tracking-tight">{`${session.user_name} on ${session.server_name}`}</h2>
        <div className="flex flex-wrap gap-2">
          {live && owner && !desktop && (
            <Button variant="destructive" onClick={() => setEnding(true)}>
              End session
            </Button>
          )}
          <BackLink />
        </div>
      </div>
      <Facts session={session} />
      {session.recording_state === "live" &&
        (owner ? (
          desktop ? (
            <DesktopWatchPane
              sessionId={session.id}
              createGuacClient={createGuacClient}
              onSessionEnded={reload}
              onEnd={() => setEnding(true)}
            />
          ) : (
            <WatchPane sessionId={session.id} createTerminal={createTerminal} onSessionEnded={reload} />
          )
        ) : (
          <p className="text-muted-foreground">You can replay this session after it ends.</p>
        ))}
      {session.recording_state === "available" &&
        (desktop ? (
          <DesktopPlayer sessionId={session.id} createPlayer={createPlayer} startAt={startAt} />
        ) : (
          <RecordingPlayer sessionId={session.id} createTerminal={createTerminal} startAt={startAt} />
        ))}
      {session.recording_state === "deleted" && (
        <p className="text-muted-foreground">{RECORDING_TEXTS.recording_deleted}</p>
      )}
      {session.recording_state === "not_recorded" && (
        <p className="text-muted-foreground">{RECORDING_TEXTS.not_recorded}</p>
      )}
      <FileActions sessionId={session.id} live={live} desktop={desktop} />
      {owner && (
        <EndSessionDialog
          session={live ? session : null}
          open={ending}
          onOpenChange={(open) => !open && setEnding(false)}
          onEnded={ended}
        />
      )}
    </div>
  );
}

function Facts({ session }: { session: RemoteSession }) {
  return (
    <section aria-label="Session" className="space-y-2 rounded-lg border bg-card px-4 py-3 text-sm">
      <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr] lg:grid-cols-[max-content_1fr_max-content_1fr]">
        <Fact term="Person">{session.user_name}</Fact>
        <Fact term="Server">{session.server_name}</Fact>
        <Fact term="Type">{PROTOCOL_LABELS[session.protocol]}</Fact>
        <Fact term="Group">{session.group_name ?? "Deleted"}</Fact>
        <Fact term="Account" mono>
          {session.account}
        </Fact>
        <Fact term="Reason">{session.reason ?? "None given"}</Fact>
        <Fact term="Source IP" mono>
          {session.source_ip ?? "Unknown"}
        </Fact>
        <Fact term="Started">{formatTime(session.started_at)}</Fact>
        <Fact term="Ended">{session.ended_at === null ? "Live" : formatTime(session.ended_at)}</Fact>
        <Fact term="End reason">{endReasonLabel(session.end_reason)}</Fact>
      </dl>
      {session.ended_by_name !== null && (
        <div>
          <p>{`Ended by ${session.ended_by_name}`}</p>
          {session.end_note !== null && <p className="text-muted-foreground">{`Note: ${session.end_note}`}</p>}
        </div>
      )}
    </section>
  );
}

function Fact({ term, mono = false, children }: { term: string; mono?: boolean; children: string }) {
  return (
    <>
      <dt className="text-muted-foreground">{term}</dt>
      <dd className={mono ? "font-mono break-all" : "break-words"}>{children}</dd>
    </>
  );
}
