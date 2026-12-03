"use client";

import { Columns2, ExternalLinkIcon } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";
import { LogViewer } from "@/components/logs/log-viewer";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { queryOf, stateFrom, type ViewState } from "@/lib/logs/sources";
import { LOG_TABS_FULL_TEXT } from "@/lib/logs/tab";
import type { Server } from "@/lib/servers";

/**
 * A server's Logs tab: the viewer for the sources of this server in the address, which keeps `tab=logs` with each
 * change. It saves no views; "Open in Logs" carries what it shows to the Logs page, which does, and "Open in Sessions"
 * to a log tab of the Sessions page.
 */
export function ServerLogsTab({ server }: { server: Server }) {
  const router = useRouter();
  const store = useTerminalStore();
  // Whether the last "Open in Sessions" was refused because five log tabs are open.
  const [full, setFull] = useState(false);
  const search = useSearchParams().toString();
  // A new object only when the address changes, so the viewer's state stays the same between renders.
  const state = useMemo<ViewState>(() => {
    const { sources, settings } = stateFrom(new URLSearchParams(search));
    return { sources: sources.filter((s) => s.server_id === server.id), settings };
  }, [search, server.id]);
  const servers = useMemo(() => [server], [server]);
  const query = queryOf(state);

  function change(next: ViewState) {
    const query = queryOf(next);
    router.replace(`/servers/${server.id}?tab=logs` + (query ? `&${query}` : ""));
  }

  function openInSessions() {
    const result = store.openLogs(state);
    setFull(!result.ok);
    if (result.ok) router.push("/sessions");
  }

  const open = (
    <div className="flex gap-2">
      <Button size="sm" variant="outline" asChild>
        <Link href={query ? `/logs?${query}` : "/logs"}>
          <ExternalLinkIcon />
          Open in Logs
        </Link>
      </Button>
      <Button size="sm" variant="outline" disabled={state.sources.length === 0} onClick={openInSessions}>
        <Columns2 />
        Open in Sessions
      </Button>
    </div>
  );
  return (
    <div className="flex flex-col gap-4">
      {full && <Alert variant="destructive">{LOG_TABS_FULL_TEXT}</Alert>}
      <LogViewer state={state} onChange={change} servers={servers} serverId={server.id} extra={open} />
    </div>
  );
}

export default ServerLogsTab;
