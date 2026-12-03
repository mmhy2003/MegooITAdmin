"use client";

import { ExternalLinkIcon } from "lucide-react";
import Link from "next/link";
import { LogViewer } from "@/components/logs/log-viewer";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Button } from "@/components/ui/button";
import { queryOf, type ViewState } from "@/lib/logs/sources";
import type { LogTabSnapshot } from "@/lib/logs/tab";
import type { Server } from "@/lib/servers";

/**
 * A log tab's pane: the viewer draws the tab's feed, which follows its sources whether drawn or not, and every change
 * goes to the workspace store. It saves no views; "Open in Logs" carries what it shows to the Logs page, which does.
 */
export function LogTabPane({ snapshot, servers }: { snapshot: LogTabSnapshot; servers: Server[] }) {
  const store = useTerminalStore();
  const tab = store.logTab(snapshot.id);
  if (tab === undefined) return null;
  const { id, view } = snapshot;
  const query = queryOf(view);
  const open = (
    <Button size="sm" variant="outline" asChild>
      <Link href={query ? `/logs?${query}` : "/logs"}>
        <ExternalLinkIcon />
        Open in Logs
      </Link>
    </Button>
  );
  return (
    <LogViewer
      state={view}
      onChange={(next: ViewState) => store.setLogView(id, next)}
      servers={servers}
      feed={tab.feed}
      extra={open}
    />
  );
}
