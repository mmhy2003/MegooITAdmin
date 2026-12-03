"use client";

import { Columns2 } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { DeleteViewDialog } from "@/components/logs/delete-view-dialog";
import { LogViewer } from "@/components/logs/log-viewer";
import { SaveViewDialog } from "@/components/logs/save-view-dialog";
import { ViewsMenu } from "@/components/logs/views-menu";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { queryOf, stateFrom, type ViewState } from "@/lib/logs/sources";
import { LOG_TABS_FULL_TEXT } from "@/lib/logs/tab";
import { bodyOf, differs, listViews, stateOf, updateView, type LogView } from "@/lib/logs/views";
import type { Server } from "@/lib/servers";

/** What the Views menu has open: saving as a new view, renaming or sharing the current one, or deleting it. */
type Editing = "new" | "edit" | "delete" | null;

function errorOf(e: unknown): string {
  return e instanceof ApiError ? e.detail : "error";
}

/**
 * The Logs page: follows the sources and settings in the address, on the servers the person sees, and keeps them as
 * saved views. The address's `view` names the view they came from; it is dropped once that view is no longer listed.
 * "Open in Sessions" carries what it shows to a log tab of the Sessions page.
 */
export function LogsPage() {
  const router = useRouter();
  const params = useSearchParams();
  const search = params.toString();
  // A new object only when the address changes, so the viewer's state stays the same between renders.
  const { view, state } = useMemo(() => {
    const { view, ...state } = stateFrom(new URLSearchParams(search));
    return { view, state };
  }, [search]);
  const [servers, setServers] = useState<Server[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [views, setViews] = useState<LogView[] | null>(null);
  const [viewError, setViewError] = useState<string | null>(null);
  // Whether the last read of the views failed: the menu then says so instead of "No saved views yet."
  const [viewsFailed, setViewsFailed] = useState(false);
  const [editing, setEditing] = useState<Editing>(null);
  const store = useTerminalStore();
  // Whether the last "Open in Sessions" was refused because five log tabs are open.
  const [full, setFull] = useState(false);

  const reload = useCallback(() => {
    listViews().then(
      (list) => {
        setViews(list);
        setViewsFailed(false);
      },
      (e: unknown) => {
        setViewError(errorOf(e));
        setViewsFailed(true);
      },
    );
  }, []);

  useEffect(() => {
    apiFetch<Server[]>("/servers").then(setServers, (e: unknown) => setError(errorOf(e)));
    reload();
  }, [reload]);

  const current = (view !== null && views?.find((v) => v.id === view)) || null;

  const go = useCallback(
    (next: ViewState, id: string | null) => {
      const query = queryOf(next, id);
      router.replace(query ? `/logs?${query}` : "/logs");
    },
    [router],
  );

  // A view deleted, unshared or out of reach since: the address keeps what it shows, without the link to it.
  const lost = views !== null && view !== null && current === null;
  useEffect(() => {
    if (lost) go(state, null);
  }, [lost, go, state]);

  function change(next: ViewState) {
    go(next, view);
  }

  async function save() {
    if (!current) return;
    setViewError(null);
    try {
      keep(await updateView(current.id, bodyOf(state, current.name, current.shared)));
    } catch (e) {
      setViewError(errorOf(e));
    }
    reload();
  }

  // A view just saved goes into the list at once: until the reload answers, the address must not lose its link to it.
  function keep(next: LogView) {
    setViews((prev) => [...(prev ?? []).filter((v) => v.id !== next.id), next]);
  }

  function saved(next: LogView) {
    keep(next);
    if (editing === "new") go(state, next.id);
    setEditing(null);
    reload();
  }

  function openInSessions() {
    const result = store.openLogs(state);
    setFull(!result.ok);
    if (result.ok) router.push("/sessions");
  }

  if (error) return <Alert variant="destructive">{messageFor(error)}</Alert>;
  if (!servers) return null;
  if (!servers.some((s) => s.can_view_logs)) {
    return (
      <p className="text-muted-foreground">
        You do not hold View logs on any server. The Owner grants it in Settings → Users.
      </p>
    );
  }
  const menu = (
    <ViewsMenu views={views ?? []} failed={viewsFailed} current={current} changed={current !== null && differs(state, current)}
      onOpen={(v) => go(stateOf(v), v.id)} onSave={save} onSaveAs={() => setEditing("new")}
      onEdit={() => setEditing("edit")} onDelete={() => setEditing("delete")} />
  );
  const extra = (
    <div className="flex gap-2">
      {menu}
      <Button size="sm" variant="outline" disabled={state.sources.length === 0} onClick={openInSessions}>
        <Columns2 />
        Open in Sessions
      </Button>
    </div>
  );
  return (
    <div className="flex flex-col gap-4">
      {current && (
        <div className="flex items-center gap-2">
          <h2 className="min-w-0 truncate text-xl font-semibold">{current.name}</h2>
          {differs(state, current) && <Badge variant="outline">Changed</Badge>}
        </div>
      )}
      {viewError && <Alert variant="destructive">{messageFor(viewError)}</Alert>}
      {full && <Alert variant="destructive">{LOG_TABS_FULL_TEXT}</Alert>}
      <LogViewer state={state} onChange={change} servers={servers} extra={extra} />
      <SaveViewDialog view={editing === "edit" ? current : null} state={state}
        open={editing === "new" || (editing === "edit" && current !== null)}
        onOpenChange={(open) => !open && setEditing(null)} onSaved={saved} />
      <DeleteViewDialog view={current} open={editing === "delete"} onOpenChange={(open) => !open && setEditing(null)}
        onDeleted={() => {
          setEditing(null);
          reload();
        }} />
    </div>
  );
}
