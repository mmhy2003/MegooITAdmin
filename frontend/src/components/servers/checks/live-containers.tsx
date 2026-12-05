"use client";

import { Ellipsis } from "lucide-react";
import Link from "next/link";
import { useCallback, useMemo, useState } from "react";
import { ConfirmDialog } from "@/components/servers/actions/confirm-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useListing } from "@/hooks/use-listing";
import { messageFor } from "@/lib/auth/messages";
import { type Container, containerTone, groupContainers, type ServerCheck, TONE_CLASSES } from "@/lib/checks";
import {
  CONTAINER_VERB_TEXTS, CONTAINER_VERBS, containerVerbsAllowed, type ContainerVerb, sendContainerAction,
} from "@/lib/containers/actions";
import { cpuBetween, type LiveAnswer, liveRows, type LiveRow, readLive } from "@/lib/containers/live";
import { encodeSource } from "@/lib/logs/sources";
import { formatBytes } from "@/lib/metrics";
import { clock } from "@/lib/processes/actions";
import { formatCpu } from "@/lib/processes/format";
import type { Server } from "@/lib/servers";
import { doneText, listingText } from "@/lib/workloads";

/** The server's Logs tab, following one container's logs. */
export function containerLogsHref(serverId: string, item: { container_id: string; name: string }): string {
  const { container_id, name } = item;
  const src = encodeSource({ kind: "container", server_id: serverId, container_id, name });
  return `/servers/${serverId}?tab=logs&src=${encodeURIComponent(src)}`;
}

/**
 * The "⋯" menu of one container's row: its verbs with Manage services and containers, and its live logs with View
 * logs. Without either there is no menu.
 */
function ContainerMenu({ serverId, row, canManage, canViewLogs, onVerb }: {
  serverId: string;
  row: LiveRow;
  canManage: boolean;
  canViewLogs: boolean;
  onVerb: (verb: ContainerVerb) => void;
}) {
  if (!canManage && !canViewLogs) return null;
  const allowed = containerVerbsAllowed(row.state);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-xs" aria-label={`Actions for ${row.name}`}>
          <Ellipsis aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {canManage &&
          CONTAINER_VERBS.map((verb) => (
            <DropdownMenuItem
              key={verb}
              variant={CONTAINER_VERB_TEXTS[verb].destructive ? "destructive" : "default"}
              disabled={!allowed[verb]}
              onSelect={() => onVerb(verb)}
            >
              {CONTAINER_VERB_TEXTS[verb].button}
            </DropdownMenuItem>
          ))}
        {canManage && canViewLogs && <DropdownMenuSeparator />}
        {canViewLogs && (
          <DropdownMenuItem asChild>
            <Link href={containerLogsHref(serverId, row)}>Open live logs</Link>
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * The live part of the Containers tab, for someone who holds View processes: the server's containers as listed 5
 * seconds after each answer while the tab is open and visible, one table per Compose project, with CPU between the last
 * two listings (one core is 100 %) and memory. A failed listing falls back to the stored list without CPU and memory.
 * With Manage services and containers the row menu sends a verb to a container, which a dialog confirms; the line of
 * the last verb sent shows above the tables and the containers are listed again at once.
 */
export function LiveContainers({ server, stored, check }: {
  server: Server;
  stored: Container[];
  check: ServerCheck<"containers">;
  now: Date;
}) {
  const read = useCallback(() => readLive(server.id), [server.id]);
  const { answer, failed, again } = useListing(read, true);

  // The last two ok answers: CPU is the growth of each container's CPU time between them.
  const [answers, setAnswers] = useState<{ previous: LiveAnswer | null; latest: LiveAnswer | null }>({
    previous: null,
    latest: null,
  });
  if (answer !== null && answer.status === "ok" && answer !== answers.latest) {
    setAnswers({ previous: answers.latest, latest: answer });
  }
  const current = failed === null ? answer : null;
  const cpu = useMemo(
    () => (answers.latest === null ? new Map<string, number | null>() : cpuBetween(answers.previous, answers.latest)),
    [answers],
  );
  const { rows, live } = liveRows(stored, current, cpu);

  let problem: string | null = null;
  if (current !== null && (current.status === "not_available" || current.status === "denied")) {
    problem = listingText(current.status, "containers");
  } else if (failed !== null || (current !== null && current.status !== "ok")) {
    if (rows.length > 0 && check.checked_at !== null) {
      problem = `Could not read the server. The list is from ${clock(check.checked_at)}; CPU and memory are not known.`;
    } else if (failed !== null) {
      problem = messageFor(failed);
    } else if (current !== null && current.status !== "ok") {
      problem = listingText(current.status, "containers");
    }
  }

  // The container and verb of the dialog; it stays set while the dialog closes, so the dialog keeps its content.
  const [acting, setActing] = useState<{ row: LiveRow; verb: ContainerVerb } | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [done, setDone] = useState<string | null>(null);

  function act(row: LiveRow, verb: ContainerVerb) {
    setActing({ row, verb });
    setDialogOpen(true);
  }

  const manage = server.can_manage_services;
  const logs = server.can_view_logs;
  const menu = manage || logs;
  const texts = acting === null ? null : CONTAINER_VERB_TEXTS[acting.verb];

  return (
    <div className="space-y-4">
      {live && current?.read_at && <p className="text-sm text-muted-foreground">Updated {clock(current.read_at)}</p>}
      {problem !== null && <p className="text-sm text-muted-foreground">{problem}</p>}
      {done !== null && (
        <p role="status" aria-label="Last action" className="text-sm">
          {done}
        </p>
      )}
      {rows.length > 0 ? (
        <div className="space-y-6">
          {groupContainers(rows).map((group) => (
            <section key={group.project ?? ""} className="space-y-2">
              <h3 className="font-medium">{group.project ?? "No Compose project"}</h3>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Name</TableHead>
                    <TableHead>Service</TableHead>
                    <TableHead>Image</TableHead>
                    <TableHead>State</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">CPU</TableHead>
                    <TableHead className="text-right">Memory</TableHead>
                    {menu && <TableHead><span className="sr-only">Actions</span></TableHead>}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {group.containers.map((item) => (
                    <TableRow key={item.container_id}>
                      <TableCell className="font-mono">{item.name}</TableCell>
                      <TableCell>{item.compose_service}</TableCell>
                      <TableCell className="font-mono">{item.image}</TableCell>
                      <TableCell>
                        <Badge variant="outline" className={TONE_CLASSES[containerTone(item.state)]}>
                          {item.state}
                        </Badge>
                      </TableCell>
                      <TableCell>{item.status}</TableCell>
                      <TableCell className="text-right tabular-nums">{formatCpu(item.cpu)}</TableCell>
                      <TableCell className="text-right tabular-nums">{formatBytes(item.memory_bytes)}</TableCell>
                      {menu && (
                        <TableCell className="w-8">
                          <ContainerMenu
                            serverId={server.id}
                            row={item}
                            canManage={manage}
                            canViewLogs={logs}
                            onVerb={(verb) => act(item, verb)}
                          />
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </section>
          ))}
        </div>
      ) : (
        live && <p>No containers on this server.</p>
      )}
      {acting !== null && texts !== null && (
        <ConfirmDialog
          open={dialogOpen}
          onOpenChange={setDialogOpen}
          title={`${texts.button} ${acting.row.name}?`}
          what={texts.what}
          button={texts.button}
          destructive={texts.destructive}
          reasonRequired={(answer?.require_reason ?? false) && acting.verb === "stop"}
          facts={[
            { label: "Image", value: acting.row.image },
            { label: "State", value: acting.row.state },
            { label: "Compose project", value: acting.row.compose_project ?? "—" },
          ]}
          targetName={acting.row.name}
          send={(reason) => sendContainerAction(server.id, acting.row.container_id, { verb: acting.verb, reason })}
          onDone={(sentTo) => {
            setDone(doneText(texts.button, sentTo.name, sentTo.at));
            again();
          }}
        />
      )}
    </div>
  );
}
