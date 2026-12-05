"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { ActionDialog } from "@/components/servers/processes/action-dialog";
import { ProcessDetails } from "@/components/servers/processes/process-details";
import { ProcessTable } from "@/components/servers/processes/process-table";
import { ProcessToolbar } from "@/components/servers/processes/process-toolbar";
import { RowMenu } from "@/components/servers/processes/row-menu";
import { ProtectedNamesDialog } from "@/components/settings/protected-names-dialog";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { messageFor } from "@/lib/auth/messages";
import { blockedBy, type Action } from "@/lib/processes/actions";
import { listNames } from "@/lib/processes/protected";
import { ProcessSocket, type ProcessRow } from "@/lib/processes/socket";
import { ProcessStore, type ProcessSnapshot } from "@/lib/processes/store";
import { keyOf, queryOf, viewFrom, visibleRows, type SortKey, type ViewState } from "@/lib/processes/view";
import type { Server } from "@/lib/servers";
import { cn } from "@/lib/utils";

/** Typing waits this long after the last key before the search goes into the address. */
const DEBOUNCE_MS = 200;

/** The columns whose first click sorts highest first; the others sort A to Z first. */
const HIGHEST_FIRST: ReadonlySet<SortKey> = new Set(["cpu", "rss", "threads"]);

function statusOf(snapshot: ProcessSnapshot): string {
  if (snapshot.paused) return "Paused";
  switch (snapshot.socket) {
    case "connecting":
      return "Connecting…";
    case "reconnecting":
      return "Reconnecting…";
    case "closed":
      return "Stopped";
    case "live":
      return snapshot.stopped !== null || snapshot.refused !== null ? "Stopped" : "Live";
  }
}

export type ProcessesTabProps = {
  server: Server;
  /** Hears each dialog of the tab open and close, so the server page pauses its refresh meanwhile. */
  onDialogChange: (open: boolean) => void;
};

/**
 * A Linux server's Processes tab: its process table, live while the tab is open. Sort, search, flat or tree and the
 * kernel-threads switch live in the address, next to `tab=processes`. Any pointer, key or wheel use tells the backend
 * someone is still watching. With Manage processes, the details panel and each row's menu start an action, which a
 * dialog confirms; the line of the last action carried out shows above the table.
 */
export function ProcessesTab({ server, onDialogChange }: ProcessesTabProps) {
  const router = useRouter();
  const search = useSearchParams().toString();
  const view = useMemo(() => viewFrom(new URLSearchParams(search)), [search]);

  // The store outlives a remount (React's strict mode mounts twice); each mount opens a socket of its own into it,
  // since a socket connects when made and cannot reopen once closed.
  const [store] = useState(() => new ProcessStore());
  const socket = useRef<ProcessSocket | null>(null);
  useEffect(() => {
    const live = new ProcessSocket({
      serverId: server.id,
      onMessage: (m) => store.handle(m),
      onStatus: (s) => store.socketStatus(s),
    });
    socket.current = live;
    return () => {
      live.close();
      socket.current = null;
    };
  }, [store, server.id]);
  const subscribe = useCallback((listener: () => void) => store.subscribe(listener), [store]);
  const read = useCallback(() => store.snapshot(), [store]);
  const snapshot = useSyncExternalStore(subscribe, read, read);

  const [selected, setSelected] = useState<string | null>(null);
  // The store keeps the selected process's last row when it ends, on any megoo-ctl.
  useEffect(() => store.select(selected), [store, selected]);
  const live = useMemo(
    () => (selected === null ? undefined : snapshot.rows.find((r) => keyOf(r) === selected)),
    [snapshot.rows, selected],
  );
  const ended = selected === null || live !== undefined ? undefined : snapshot.ended[selected];
  const current = live ?? ended;
  const canRead = snapshot.ctl !== null && snapshot.ctl >= 2 && ended === undefined;

  // Open ports and open files are read once a process is selected, on megoo-ctl 2 or later, and again on Refresh.
  const readDetails = useCallback(
    (key: string) => {
      const [pid, start] = key.split(":").map(Number);
      store.askDetails(pid, start);
      socket.current?.details(pid, start);
    },
    [store],
  );
  useEffect(() => {
    if (selected !== null && canRead) readDetails(selected);
  }, [selected, canRead, readDetails]);

  // The search filters as it is typed, and goes into the address once typing stops. A search that comes from the
  // address and is not the last one this tab handed on (another link, Back) replaces what the field holds.
  const [text, setText] = useState(view.q);
  const [given, setGiven] = useState(view.q);
  const [sent, setSent] = useState<string | null>(null);
  if (given !== view.q) {
    setGiven(view.q);
    if (view.q !== sent) setText(view.q);
  }
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(view);
  useEffect(() => {
    latest.current = view;
  }, [view]);
  useEffect(
    () => () => {
      if (timer.current !== null) clearTimeout(timer.current);
    },
    [],
  );

  function replace(next: ViewState) {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
    setSent(next.q);
    const query = queryOf(next);
    router.replace(`/servers/${server.id}?tab=processes` + (query ? `&${query}` : ""));
  }

  function type(value: string) {
    setText(value);
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = setTimeout(() => replace({ ...latest.current, q: value }), DEBOUNCE_MS);
  }

  function sortBy(key: SortKey) {
    const dir = view.sort === key ? (view.dir === "asc" ? "desc" : "asc") : HIGHEST_FIRST.has(key) ? "desc" : "asc";
    replace({ ...view, q: text, sort: key, dir });
  }

  function pause(paused: boolean) {
    if (paused) store.pause();
    else store.resume();
  }

  // The process and action of the dialog; it stays set while the dialog closes, so the dialog keeps its content.
  const [acting, setActing] = useState<{ row: ProcessRow; action: Action } | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [done, setDone] = useState<string | null>(null);

  function act(row: ProcessRow, action: Action) {
    setActing({ row, action });
    setDialogOpen(true);
    onDialogChange(true);
  }

  function openDialog(open: boolean) {
    setDialogOpen(open);
    onDialogChange(open);
  }

  // Whether this person edits the group's protected names, read once. Closing their dialog watches again, so the
  // feed reads the names afresh and the locks follow.
  const [canProtect, setCanProtect] = useState(false);
  const [protecting, setProtecting] = useState(false);
  useEffect(() => {
    let live = true;
    listNames(server.group_id).then(
      (list) => live && setCanProtect(list.can_manage),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [server.group_id]);

  function openProtected(open: boolean) {
    setProtecting(open);
    onDialogChange(open);
    if (!open) socket.current?.watch();
  }

  const shown = useMemo(() => ({ ...view, q: text }), [view, text]);
  const rows = useMemo(() => visibleRows(snapshot.rows, shown), [snapshot.rows, shown]);
  const active = () => socket.current?.active();
  const { stopped, refused } = snapshot;
  const manage = server.can_manage_processes;

  return (
    <div className="flex flex-col gap-3" onPointerDown={active} onKeyDown={active} onWheel={active}>
      <ProcessToolbar
        view={view}
        text={text}
        onText={type}
        onView={(next) => replace({ ...next, q: text })}
        paused={snapshot.paused}
        onPause={pause}
        status={statusOf(snapshot)}
        onProtectedNames={canProtect ? () => openProtected(true) : undefined}
      />
      {snapshot.truncated && (
        <p className="text-sm text-muted-foreground">Only the first 5,000 processes are listed.</p>
      )}
      {snapshot.hidden && (
        <p className="text-sm text-muted-foreground">
          Only megoo&apos;s processes are listed: /proc hides other accounts on this server.
        </p>
      )}
      {stopped === "idle" ? (
        <Alert>
          <AlertDescription className="flex flex-wrap items-center justify-between gap-3 text-foreground">
            <p>Stopped after 30 minutes without use.</p>
            <Button size="sm" onClick={() => socket.current?.watch()}>
              Resume
            </Button>
          </AlertDescription>
        </Alert>
      ) : (
        stopped !== null && <Alert variant="destructive">{messageFor(stopped)}</Alert>
      )}
      {refused !== null && <Alert variant="destructive">{messageFor(refused)}</Alert>}
      {done !== null && (
        <p role="status" aria-label="Last action" className="text-sm">
          {done}
        </p>
      )}
      <div className={cn("grid items-start gap-3", current !== undefined && "lg:grid-cols-[1fr_24rem]")}>
        <div className="min-w-0">
          <ProcessTable
            rows={rows}
            view={view}
            onSort={sortBy}
            memoryTotal={snapshot.memoryTotal}
            selected={selected}
            onSelect={setSelected}
            empty={snapshot.time === null ? "Reading the process table…" : "No process matches."}
            menu={
              manage
                ? (row) => (
                    <RowMenu
                      name={row.name}
                      blocked={blockedBy(row, snapshot.ctl, false)}
                      onAction={(action) => act(row, action)}
                    />
                  )
                : undefined
            }
          />
        </div>
        {current !== undefined && (
          <ProcessDetails
            row={current}
            ended={ended !== undefined}
            rows={snapshot.rows}
            ctl={snapshot.ctl}
            memoryTotal={snapshot.memoryTotal}
            details={snapshot.details[keyOf(current)]}
            onSelect={setSelected}
            onRefresh={() => readDetails(keyOf(current))}
            onClose={() => setSelected(null)}
            actions={
              manage
                ? {
                    blocked: blockedBy(current, snapshot.ctl, ended !== undefined),
                    onAction: (action) => act(current, action),
                  }
                : undefined
            }
          />
        )}
      </div>
      {acting !== null && (
        <ActionDialog
          server={server}
          row={acting.row}
          action={acting.action}
          requireReason={snapshot.requireReason}
          open={dialogOpen}
          onOpenChange={openDialog}
          onDone={setDone}
        />
      )}
      <ProtectedNamesDialog
        group={{ id: server.group_id, name: server.group_name }}
        open={protecting}
        onOpenChange={openProtected}
      />
    </div>
  );
}

export default ProcessesTab;
