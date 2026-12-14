"use client";

import { Pencil, PlugZap, Trash2, TriangleAlertIcon } from "lucide-react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ServerAlertBanner } from "@/components/alerts/server-alert-banner";
import { ServerAlertsTab } from "@/components/alerts/server-alerts-tab";
import { EventTimeline } from "@/components/audit/event-timeline";
import { formatTime, type Me } from "@/components/profile/profile-page";
import { CertificatesCard } from "@/components/servers/checks/certificates-card";
import { ContainersSummaryCard } from "@/components/servers/checks/containers-summary-card";
import { ContainersTab } from "@/components/servers/checks/containers-tab";
import { LoginsCard } from "@/components/servers/checks/logins-card";
import { ServicesCard } from "@/components/servers/checks/services-card";
import { TopProcessesCard } from "@/components/servers/checks/top-processes-card";
import { UpdatesCard } from "@/components/servers/checks/updates-card";
import { ConnectionResult } from "@/components/servers/connection-result";
import { DesktopAccountsCard } from "@/components/servers/desktop-accounts-card";
import { Field } from "@/components/servers/field";
import { HostKeyDialog } from "@/components/servers/host-key-dialog";
import { MonitoringBadge } from "@/components/servers/monitoring-badge";
import { MonitoringCard } from "@/components/servers/monitoring-card";
import { LiveStrip } from "@/components/servers/performance/live-strip";
import { PlatformAccessCard } from "@/components/servers/platform-access-card";
import { RemoveServerDialog } from "@/components/servers/remove-server-dialog";
import { ReviewHostKeyDialog } from "@/components/servers/review-host-key-dialog";
import { ServerDialog } from "@/components/servers/server-dialog";
import { ConnectMenu } from "@/components/sessions/connect-menu";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { useRefresh } from "@/hooks/use-refresh";
import type { ServerGroup } from "@/lib/access";
import type { Alert as ServerAlert } from "@/lib/alerts";
import { ApiError, apiFetch } from "@/lib/api";
import type { Reader } from "@/lib/audit/links";
import { messageFor } from "@/lib/auth/messages";
import { checkOf, type ChecksResponse, type Container } from "@/lib/checks";
import { rangeFrom, type RangeName } from "@/lib/metrics";
import { OS_LABELS, type ConnectionTestResult, type HostKeyState, type Server } from "@/lib/servers";

/** What the Edit dialog offers: the groups the person manages and the tags in use. */
type Choices = { groups: ServerGroup[]; tags: string[] };

/** A Linux server's checks, containers and alerts, as read together. */
type Facts = { checks: ChecksResponse; containers: Container[]; alerts: ServerAlert[] };

type Tab = "overview" | "processes" | "performance" | "services" | "containers" | "logs" | "alerts" | "audit";

/**
 * The tabs every Linux server has besides Overview; Processes and Services are added for people who hold View processes
 * on it, and Logs for those who hold View logs.
 */
const LINUX_TABS: readonly Tab[] = ["performance", "containers", "alerts"];

// The charts and Recharts load only when the Performance tab opens, never with Overview.
const PerformanceTab = dynamic(() => import("@/components/servers/performance/performance-tab"), {
  ssr: false,
  loading: () => <Skeleton className="h-64" />,
});

// The log viewer loads only when the Logs tab opens.
const LogsTab = dynamic(() => import("@/components/logs/server-logs-tab"), {
  ssr: false,
  loading: () => <Skeleton className="h-64" />,
});

// The process table and its socket load only when the Processes tab opens.
const ProcessesTab = dynamic(() => import("@/components/servers/processes/processes-tab"), {
  ssr: false,
  loading: () => <Skeleton className="h-64" />,
});

// The unit table loads only when the Services tab opens.
const ServicesTab = dynamic(() => import("@/components/servers/services/services-tab"), {
  ssr: false,
  loading: () => <Skeleton className="h-64" />,
});

/** The Audit tab: the Timeline of this one server's events, for the reader of `/auth/me`. */
function ServerAuditTab({ serverId }: { serverId: string }) {
  const [reader, setReader] = useState<Reader | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<Me>("/auth/me").then(
      (me) => setReader({ role: me.user.platform_role, userId: me.user.id }),
      (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
    );
  }, []);

  if (error) return <Alert variant="destructive">{messageFor(error)}</Alert>;
  if (reader === null) return <Skeleton className="h-40 w-full" />;
  return (
    <EventTimeline
      basePath={`/servers/${serverId}`}
      baseQuery={{ tab: "audit" }}
      fixed={{ server: serverId }}
      reader={reader}
    />
  );
}

const TAB_CLASSES = {
  selected: "-mb-px border-b-2 border-primary px-3 py-2 text-sm font-semibold",
  other: "-mb-px border-b-2 border-transparent px-3 py-2 text-sm text-muted-foreground hover:text-foreground",
};

/** The badge beside the OS badge for each state of a server's host key, or of a Windows server's certificate. */
const STATE_BADGES: Record<Exclude<HostKeyState, "none">, { label: string; variant: "secondary" | "outline" | "destructive" }> =
  {
    pinned: { label: "pinned", variant: "secondary" },
    not_pinned: { label: "not pinned", variant: "outline" },
    changed: { label: "changed", variant: "destructive" },
  };

/**
 * One server's page: its name and badges, the Overview tab and, for a Linux server, Processes (with View processes),
 * Performance, Services (with View processes), Containers, Logs (with View logs) and Alerts, then Audit for every
 * server, with a banner above the tabs while alerts fire.
 */
export function ServerPage({ serverId }: { serverId: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const wanted = params.get("tab");
  const range = rangeFrom(params);
  const [server, setServer] = useState<Server | null>(null);
  const [facts, setFacts] = useState<Facts | null>(null);
  const [now, setNow] = useState(() => new Date());
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [choices, setChoices] = useState<Choices | null>(null);
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [pinning, setPinning] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [testing, setTesting] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [result, setResult] = useState<ConnectionTestResult | null>(null);
  const [testError, setTestError] = useState<string | null>(null);
  // Each foreground read takes a number; an answer is applied only while its read is still the latest.
  const reads = useRef(0);

  /** Reads a Linux server's checks, containers and alerts; the answer counts only while `read` is the latest. */
  const readFacts = useCallback(
    (read: number, background: boolean) => {
      const get = <T,>(path: string) => (background ? apiFetch<T>(path, { background: true }) : apiFetch<T>(path));
      Promise.all([
        get<ChecksResponse>(`/servers/${serverId}/checks`),
        get<Container[]>(`/servers/${serverId}/containers`),
        get<ServerAlert[]>(`/servers/${serverId}/alerts`),
      ]).then(
        ([checks, containers, alerts]) => {
          if (read !== reads.current) return;
          setFacts({ checks, containers, alerts });
          setNow(new Date());
        },
        (e: unknown) => {
          if (read !== reads.current || background) return;
          setError(e instanceof ApiError ? e.detail : "error");
        },
      );
    },
    [serverId],
  );

  const reload = useCallback(() => {
    const read = ++reads.current;
    return apiFetch<Server>(`/servers/${serverId}`).then(
      (found) => {
        if (read !== reads.current) return;
        setServer(found);
        setMissing(false);
        setError(null);
        if (found.os === "linux") readFacts(read, false);
      },
      (e: unknown) => {
        if (read !== reads.current) return;
        if (e instanceof ApiError && e.status === 404) {
          setServer(null);
          setMissing(true);
        } else {
          setError(e instanceof ApiError ? e.detail : "error");
        }
      },
    );
  }, [serverId, readFacts]);

  useEffect(() => {
    void reload();
  }, [reload]);

  /** The automatic re-read: it takes no number, so a newer read wins, and a failure other than 404 shows nothing. */
  const refresh = useCallback(() => {
    const read = reads.current;
    apiFetch<Server>(`/servers/${serverId}`, { background: true }).then(
      (found) => {
        if (reads.current !== read) return;
        setServer(found);
        if (found.os === "linux") readFacts(read, true);
      },
      (e: unknown) => {
        if (reads.current === read && e instanceof ApiError && e.status === 404) {
          setServer(null);
          setMissing(true);
        }
      },
    );
  }, [serverId, readFacts]);

  useRefresh(refresh, !editing && !removing && !pinning && !reviewing && !testing && !connecting);

  function edit() {
    Promise.all([apiFetch<ServerGroup[]>("/server-groups"), apiFetch<string[]>("/server-tags")]).then(
      ([groups, tags]) => {
        setChoices({ groups: groups.filter((g) => g.can_manage), tags });
        setEditing(true);
      },
      (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"),
    );
  }

  function saved() {
    setEditing(false);
    void reload();
  }

  async function testConnection() {
    setTesting(true);
    setResult(null);
    setTestError(null);
    try {
      setResult(await apiFetch<ConnectionTestResult>(`/servers/${serverId}/connection-test`, { method: "POST" }));
      void reload();
    } catch (e) {
      setTestError(messageFor(e instanceof ApiError ? e.detail : "error"));
      if (e instanceof ApiError && [403, 404, 409].includes(e.status)) void reload();
    }
    setTesting(false);
  }

  /** A pin or a review changed the server: show it as it is now, without the last test's result. */
  function keyChanged(changed: Server) {
    setPinning(false);
    setReviewing(false);
    reads.current += 1;
    setServer(changed);
    setResult(null);
    setTestError(null);
  }

  function showTab(to: Tab) {
    router.replace(`/servers/${serverId}` + (to === "overview" ? "" : `?tab=${to}`), { scroll: false });
  }

  function showRange(to: RangeName) {
    router.replace(`/servers/${serverId}?tab=performance` + (to === "live" ? "" : `&range=${to}`), { scroll: false });
  }

  const linux = server?.os === "linux";
  // A Windows server has only Overview and Audit, whatever the address asks for.
  const tabs: readonly Tab[] = [
    ...LINUX_TABS,
    ...(server?.can_view_logs ? (["logs"] as const) : []),
    ...(server?.can_view_processes ? (["processes", "services"] as const) : []),
  ];
  const tab: Tab = wanted === "audit" ? "audit" : (linux && tabs.find((name) => name === wanted)) || "overview";
  const accounts = server?.connection_settings.terminal_accounts ?? [];
  // A Windows server pins its RDP certificate where a Linux server pins its SSH host key.
  const certificate = server?.os === "windows";
  const Key = certificate ? "Certificate" : "Host key";
  const key = certificate ? "certificate" : "host key";
  const firing = linux && facts ? facts.alerts.filter((alert) => alert.state === "firing") : [];

  if (missing) {
    return (
      <Card>
        <CardContent className="space-y-4">
          <p>This server does not exist, or you cannot see it.</p>
          <Button variant="outline" asChild>
            <Link href="/servers">Back to servers</Link>
          </Button>
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      {error && <Alert variant="destructive">{messageFor(error)}</Alert>}
      {server && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-xl font-semibold tracking-tight">{server.name}</h2>
              <MonitoringBadge monitoring={server.monitoring} />
              <Badge variant="secondary">{OS_LABELS[server.os]}</Badge>
              {server.host_key_state !== "none" && (
                <Badge variant={STATE_BADGES[server.host_key_state].variant}>
                  {`${Key} ${STATE_BADGES[server.host_key_state].label}`}
                </Badge>
              )}
              <Badge variant="outline">{server.group_name}</Badge>
            </div>
            <div className="flex flex-wrap gap-2">
              <ConnectMenu server={server} variant="connect" onDialogChange={setConnecting} />
              {server.can_connect && server.host_key_state !== "none" && (
                <Button
                  variant="outline"
                  disabled={testing || server.host_key_state !== "pinned"}
                  onClick={() => void testConnection()}
                >
                  <PlugZap aria-hidden />
                  {testing ? "Testing…" : "Test connection"}
                </Button>
              )}
              {server.can_manage && (
                <>
                  <Button variant="outline" onClick={edit}>
                    <Pencil aria-hidden />
                    Edit
                  </Button>
                  <Button variant="outline" onClick={() => setRemoving(true)}>
                    <Trash2 aria-hidden />
                    Remove
                  </Button>
                </>
              )}
            </div>
          </div>
          {linux && server.can_manage && accounts.length === 0 && (
            <Alert role="status">
              Terminals are off for this server. Add a terminal account in Edit to turn them on.
            </Alert>
          )}
          {server.desktop_protocol === "vnc" && (
            <Alert className="border-amber text-amber-ink">
              <TriangleAlertIcon aria-hidden />
              <AlertDescription className="text-amber-ink">
                VNC is not encrypted and the server is not verified.
              </AlertDescription>
            </Alert>
          )}
          {result && <ConnectionResult result={result} />}
          {testError && <Alert variant="destructive">{testError}</Alert>}
          {server.host_key_state === "not_pinned" && (
            <Alert>
              <AlertDescription className="flex flex-wrap items-center justify-between gap-3 text-foreground">
                <p>
                  The {key} of {server.name} is not pinned yet. Nothing connects to it until it is.
                </p>
                {server.can_manage ? (
                  <Button size="sm" onClick={() => setPinning(true)}>
                    Pin {key}
                  </Button>
                ) : (
                  <p>Ask an Admin of {server.group_name} to pin it.</p>
                )}
              </AlertDescription>
            </Alert>
          )}
          {server.host_key_state === "changed" && (
            <Alert variant="destructive">
              <AlertTitle>
                {certificate
                  ? `Certificate changed: desktops of ${server.name} are blocked`
                  : `Host key changed: connections to ${server.name} are blocked`}
              </AlertTitle>
              <AlertDescription>
                {server.host_key_changed_at &&
                  (certificate ? (
                    <p>
                      On {formatTime(server.host_key_changed_at)} the server presented another certificate than the
                      pinned one. It may have been renewed, or someone may be in the way.
                    </p>
                  ) : (
                    <p>
                      On {formatTime(server.host_key_changed_at)} the server presented another host key than the
                      pinned one. The server may have been reinstalled, or someone may be in the way.
                    </p>
                  ))}
                {server.host_key_offered === null && (
                  <p>{certificate ? "The new certificate could not be read." : "The new key could not be read."}</p>
                )}
                {server.can_manage ? (
                  <Button size="sm" variant="destructive" onClick={() => setReviewing(true)}>
                    Review {key}
                  </Button>
                ) : (
                  <p>An Admin of {server.group_name} must review it.</p>
                )}
              </AlertDescription>
            </Alert>
          )}
          <ServerAlertBanner serverId={serverId} alerts={firing} />
          <div role="tablist" aria-label="Server" className="flex gap-2 border-b">
            <button
              type="button"
              role="tab"
              id="server-tab-overview"
              aria-selected={tab === "overview"}
              aria-controls="server-tab-panel"
              className={tab === "overview" ? TAB_CLASSES.selected : TAB_CLASSES.other}
              onClick={() => showTab("overview")}
            >
              Overview
            </button>
            {linux && (
              <>
                {server.can_view_processes && (
                  <button
                    type="button"
                    role="tab"
                    id="server-tab-processes"
                    aria-selected={tab === "processes"}
                    aria-controls="server-tab-panel"
                    className={tab === "processes" ? TAB_CLASSES.selected : TAB_CLASSES.other}
                    onClick={() => showTab("processes")}
                  >
                    Processes
                  </button>
                )}
                <button
                  type="button"
                  role="tab"
                  id="server-tab-performance"
                  aria-selected={tab === "performance"}
                  aria-controls="server-tab-panel"
                  className={tab === "performance" ? TAB_CLASSES.selected : TAB_CLASSES.other}
                  onClick={() => showTab("performance")}
                >
                  Performance
                </button>
                {server.can_view_processes && (
                  <button
                    type="button"
                    role="tab"
                    id="server-tab-services"
                    aria-selected={tab === "services"}
                    aria-controls="server-tab-panel"
                    className={tab === "services" ? TAB_CLASSES.selected : TAB_CLASSES.other}
                    onClick={() => showTab("services")}
                  >
                    Services
                  </button>
                )}
                <button
                  type="button"
                  role="tab"
                  id="server-tab-containers"
                  aria-selected={tab === "containers"}
                  aria-controls="server-tab-panel"
                  className={tab === "containers" ? TAB_CLASSES.selected : TAB_CLASSES.other}
                  onClick={() => showTab("containers")}
                >
                  {facts ? `Containers (${facts.containers.length})` : "Containers"}
                </button>
                {server.can_view_logs && (
                  <button
                    type="button"
                    role="tab"
                    id="server-tab-logs"
                    aria-selected={tab === "logs"}
                    aria-controls="server-tab-panel"
                    className={tab === "logs" ? TAB_CLASSES.selected : TAB_CLASSES.other}
                    onClick={() => showTab("logs")}
                  >
                    Logs
                  </button>
                )}
                <button
                  type="button"
                  role="tab"
                  id="server-tab-alerts"
                  aria-selected={tab === "alerts"}
                  aria-controls="server-tab-panel"
                  className={tab === "alerts" ? TAB_CLASSES.selected : TAB_CLASSES.other}
                  onClick={() => showTab("alerts")}
                >
                  Alerts
                  {firing.length > 0 && (
                    <>
                      {" "}
                      <Badge variant="destructive">{firing.length}</Badge>
                    </>
                  )}
                </button>
              </>
            )}
            <button
              type="button"
              role="tab"
              id="server-tab-audit"
              aria-selected={tab === "audit"}
              aria-controls="server-tab-panel"
              className={tab === "audit" ? TAB_CLASSES.selected : TAB_CLASSES.other}
              onClick={() => showTab("audit")}
            >
              Audit
            </button>
          </div>
          <div
            role="tabpanel"
            id="server-tab-panel"
            aria-labelledby={`server-tab-${tab}`}
            className="space-y-6"
          >
            {tab === "processes" ? (
              <ProcessesTab server={server} onDialogChange={setConnecting} />
            ) : tab === "performance" ? (
              <PerformanceTab server={server} range={range} onRange={showRange} />
            ) : tab === "services" ? (
              <ServicesTab server={server} onDialogChange={setConnecting} />
            ) : tab === "containers" ? (
              facts && (
                <ContainersTab
                  check={checkOf(facts.checks, "containers")}
                  containers={facts.containers}
                  now={now}
                  serverId={serverId}
                  canViewLogs={server.can_view_logs}
                  server={server}
                />
              )
            ) : tab === "logs" ? (
              <LogsTab server={server} />
            ) : tab === "alerts" ? (
              facts && <ServerAlertsTab serverId={serverId} alerts={facts.alerts} />
            ) : tab === "audit" ? (
              <ServerAuditTab serverId={serverId} />
            ) : (
              <>
                {linux &&
                  (server.monitoring?.state === "reachable" || server.monitoring?.state === "unreachable") && (
                    <LiveStrip server={server} />
                  )}
                <MonitoringCard server={server} />
                {linux && facts && (
                  <div className="grid gap-6 md:grid-cols-2">
                    <ServicesCard check={checkOf(facts.checks, "services")} now={now} />
                    <UpdatesCard check={checkOf(facts.checks, "updates")} now={now} />
                    <LoginsCard check={checkOf(facts.checks, "logins")} now={now} />
                    <CertificatesCard check={checkOf(facts.checks, "certificates")} now={now} />
                    <TopProcessesCard
                      check={checkOf(facts.checks, "processes")}
                      now={now}
                      canView={facts.checks.can_view_processes}
                      groupName={server.group_name}
                    />
                    <ContainersSummaryCard
                      check={checkOf(facts.checks, "containers")}
                      now={now}
                      href={`/servers/${serverId}?tab=containers`}
                    />
                  </div>
                )}
                <div className="grid gap-6 md:grid-cols-2">
                  <Card>
                    <CardHeader>
                      <CardTitle>
                        <h3>Connection</h3>
                      </CardTitle>
                    </CardHeader>
                    <CardContent>
                      <dl className="space-y-3">
                        <Field label="Address">
                          <span className="font-mono">{server.address}</span>
                        </Field>
                        <Field label="Port">
                          <span className="font-mono">{server.port}</span>
                        </Field>
                        <Field label="Login account">
                          <span className="font-mono">{server.connection_settings.username}</span>
                        </Field>
                        {certificate ? (
                          server.host_key_state !== "none" && (
                            <Field label="Certificate">
                              {server.host_key_fingerprint === null ? (
                                <span className="text-muted-foreground">Not pinned yet</span>
                              ) : (
                                <div className="space-y-1">
                                  <span className="block font-mono break-all">{server.host_key_fingerprint}</span>
                                  {server.certificate && (
                                    <span className="block text-sm break-all">{server.certificate.subject}</span>
                                  )}
                                  <span className="block text-sm text-muted-foreground">
                                    {server.certificate && `Expires ${formatTime(server.certificate.not_after)}`}
                                    {server.certificate && server.host_key_pinned_at && " · "}
                                    {server.host_key_pinned_at && `Pinned ${formatTime(server.host_key_pinned_at)}`}
                                  </span>
                                </div>
                              )}
                            </Field>
                          )
                        ) : (
                          <Field label="Host key">
                            {server.host_key_fingerprint === null ? (
                              <span className="text-muted-foreground">Not pinned yet</span>
                            ) : (
                              <div className="space-y-1">
                                <span className="block font-mono break-all">{server.host_key_fingerprint}</span>
                                <span className="block text-sm text-muted-foreground">
                                  {server.host_key_type}
                                  {server.host_key_pinned_at && ` · Pinned ${formatTime(server.host_key_pinned_at)}`}
                                </span>
                              </div>
                            )}
                          </Field>
                        )}
                      </dl>
                    </CardContent>
                  </Card>
                  <Card>
                    <CardHeader>
                      <CardTitle>
                        <h3>Details</h3>
                      </CardTitle>
                    </CardHeader>
                    <CardContent>
                      <dl className="space-y-3">
                        <Field label="Server group">{server.group_name}</Field>
                        <Field label="Operating system">{OS_LABELS[server.os]}</Field>
                        <Field label="Role">{server.role ?? <span className="text-muted-foreground">None</span>}</Field>
                        <Field label="Tags">
                          {server.tags.length > 0 ? (
                            <div className="flex flex-wrap gap-1">
                              {server.tags.map((tag) => (
                                <Badge key={tag} variant="secondary">
                                  {tag}
                                </Badge>
                              ))}
                            </div>
                          ) : (
                            <span className="text-muted-foreground">None</span>
                          )}
                        </Field>
                        <Field label="Registered">{formatTime(server.created_at)}</Field>
                        <Field label="Last changed">{formatTime(server.updated_at)}</Field>
                      </dl>
                    </CardContent>
                  </Card>
                </div>
                {server.can_manage && server.os === "linux" && (
                  <PlatformAccessCard username={server.connection_settings.username} />
                )}
                {server.can_manage && server.desktop_protocol !== null && (
                  <DesktopAccountsCard
                    serverId={serverId}
                    protocol={server.desktop_protocol}
                    onChanged={() => void reload()}
                  />
                )}
              </>
            )}
          </div>
          <HostKeyDialog
            server={server}
            open={pinning}
            onOpenChange={setPinning}
            onPinned={keyChanged}
            onStale={() => void reload()}
          />
          <ReviewHostKeyDialog
            server={server}
            open={reviewing}
            onOpenChange={setReviewing}
            onDone={keyChanged}
            onStale={() => void reload()}
          />
        </>
      )}
      <ServerDialog
        server={server}
        groups={choices?.groups ?? []}
        defaultGroupId={null}
        tags={choices?.tags ?? []}
        open={editing && server !== null}
        onOpenChange={setEditing}
        onSaved={saved}
        onStale={() => void reload()}
      />
      <RemoveServerDialog
        server={server}
        open={removing}
        onOpenChange={setRemoving}
        onRemoved={() => router.push("/servers")}
      />
    </div>
  );
}
