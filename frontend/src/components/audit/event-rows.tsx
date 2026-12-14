import type { ReactNode } from "react";
import { ActorBadge } from "@/components/audit/actor-badge";
import { formatTime } from "@/components/profile/profile-page";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { riskOf } from "@/lib/assistant/risk";
import type { AuditEvent } from "@/lib/audit/api";
import type { Result } from "@/lib/audit/filters";
import { RESULT_LABELS, actorTypeOf } from "@/lib/audit/format";

export type ExtraColumn = { title: string; cell: (e: AuditEvent) => ReactNode };

function resultLabel(result: string): string {
  return Object.hasOwn(RESULT_LABELS, result) ? RESULT_LABELS[result as Result] : result;
}

/** The actor's name; a person's is a button that narrows the timeline to them. */
function ActorName({ e, onPerson }: { e: AuditEvent; onPerson: (id: string) => void }) {
  const id = e.actor.id;
  if (actorTypeOf(e) !== "human" || id === null) return <span>{e.actor.name}</span>;
  return (
    <button
      type="button"
      className="text-left underline-offset-4 hover:underline"
      onClick={(click) => {
        click.stopPropagation();
        onPerson(id);
      }}
    >
      {e.actor.name}
    </button>
  );
}

/** Events as table rows, newest first as given; the risk colour is the row's left border. */
export function EventRows({
  events,
  selected,
  onOpen,
  onPerson,
  extraColumn,
}: {
  events: AuditEvent[];
  selected: number | null;
  onOpen: (seq: number) => void;
  onPerson: (id: string) => void;
  extraColumn?: ExtraColumn;
}) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Time</TableHead>
          <TableHead>Actor</TableHead>
          <TableHead>Action</TableHead>
          <TableHead>Target</TableHead>
          <TableHead>Result</TableHead>
          <TableHead>Risk</TableHead>
          {extraColumn && <TableHead>{extraColumn.title}</TableHead>}
        </TableRow>
      </TableHeader>
      <TableBody>
        {events.map((e) => {
          const risk = e.risk_class === null ? null : riskOf(e.risk_class);
          return (
            <TableRow
              key={e.seq}
              aria-selected={e.seq === selected}
              className={`cursor-pointer border-l-4 ${risk?.border ?? "border-transparent"}`}
              onClick={() => onOpen(e.seq)}
            >
              <TableCell className="whitespace-nowrap">{formatTime(e.time)}</TableCell>
              <TableCell>
                <span className="flex items-center gap-2">
                  <ActorBadge type={actorTypeOf(e)} />
                  <ActorName e={e} onPerson={onPerson} />
                </span>
              </TableCell>
              <TableCell>
                <span className="font-mono text-xs">{e.action}</span>
              </TableCell>
              <TableCell>
                {e.target === null ? (
                  <span className="text-muted-foreground">—</span>
                ) : (
                  <span className="flex items-baseline gap-2">
                    {e.target.type && <span className="text-xs text-muted-foreground">{e.target.type}</span>}
                    <span>{e.target.name ?? e.target.id}</span>
                  </span>
                )}
              </TableCell>
              <TableCell>{resultLabel(e.result)}</TableCell>
              <TableCell>
                {risk && (
                  <Badge variant="outline" className={`border-transparent ${risk.text} ${risk.bg}`}>
                    {risk.label}
                  </Badge>
                )}
              </TableCell>
              {extraColumn && <TableCell>{extraColumn.cell(e)}</TableCell>}
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
