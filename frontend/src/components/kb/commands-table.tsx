"use client";

import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { KbCommand } from "@/lib/kb/api";

/** The number of commands shown before the rest folds. */
const SHOWN = 10;

/** How a command ended; a dash while it has no result. */
function Result({ command }: { command: KbCommand }) {
  if (command.timed_out) return <span className="text-pink-ink">timed out</span>;
  if (command.exit_status !== null) {
    return (
      <span className={command.exit_status === 0 ? "text-green-ink" : "text-pink-ink"}>
        {`exit ${command.exit_status}`}
      </span>
    );
  }
  return command.error === null ? "—" : <span className="text-pink-ink">{command.error}</span>;
}

/** The commands behind a resolution, in the order they ran, each with its audit event when the person may see it. */
export function CommandsTable({ commands }: { commands: KbCommand[] }) {
  const [open, setOpen] = useState(false);
  const folded = !open && commands.length > SHOWN;
  return (
    <section className="space-y-2">
      <h3 className="text-base font-semibold">Commands that ran</h3>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Server</TableHead>
            <TableHead>Command</TableHead>
            <TableHead>Result</TableHead>
            <TableHead>Audit</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {(folded ? commands.slice(0, SHOWN) : commands).map((command) => (
            <TableRow key={command.execution_id}>
              <TableCell className="align-top">{command.server}</TableCell>
              <TableCell className="min-w-48 align-top font-mono text-xs break-all whitespace-pre-wrap">
                {command.command ?? (
                  <span className="text-muted-foreground">Not shown: the vault could not check this text.</span>
                )}
              </TableCell>
              <TableCell className="align-top whitespace-normal">
                <Result command={command} />
              </TableCell>
              <TableCell className="align-top">
                {command.audit_event === null ? (
                  "—"
                ) : (
                  <Link
                    href={`/audit?chain=${command.audit_event}`}
                    className="text-cyan-ink underline underline-offset-4"
                  >
                    Open in the audit log
                  </Link>
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {folded && (
        <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
          {`Show all ${commands.length} commands`}
        </Button>
      )}
    </section>
  );
}
