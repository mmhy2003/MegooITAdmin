"use client";

import { ArrowDown, ArrowUp } from "lucide-react";
import { UnitMenu } from "@/components/servers/services/unit-menu";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { type Tone, TONE_CLASSES } from "@/lib/checks";
import { formatBytes } from "@/lib/metrics";
import { formatStarted } from "@/lib/processes/format";
import type { UnitVerb } from "@/lib/units/actions";
import type { Unit } from "@/lib/units/listing";
import type { UnitSortKey, UnitView } from "@/lib/units/view";
import { cn } from "@/lib/utils";

const DASH = "—";

/** The sortable columns in order; the description is not sortable. */
const COLUMNS: readonly { key: UnitSortKey | null; title: string; numeric?: boolean }[] = [
  { key: "unit", title: "Unit" },
  { key: null, title: "Description" },
  { key: "state", title: "State" },
  { key: "enabled", title: "Starts at boot" },
  { key: "memory", title: "Memory", numeric: true },
  { key: "since", title: "Since" },
];

/** The tone of a unit's state badge: failed pink, running green, changing amber, anything else muted. */
export function unitTone(state: string): Tone {
  if (state === "failed") return "pink";
  if (state === "running") return "green";
  if (state === "activating" || state === "deactivating" || state === "reloading") return "amber";
  return "muted";
}

/**
 * The units of a server: header buttons sort them, a click selects a row, the last column holds the row menu. Stale
 * rows, kept from an earlier listing, are greyed.
 */
export function UnitTable({
  units,
  view,
  selected,
  stale,
  canManage,
  canViewLogs,
  serverId,
  onSort,
  onSelect,
  onVerb,
}: {
  units: Unit[];
  view: UnitView;
  selected: string | null;
  stale: boolean;
  canManage: boolean;
  canViewLogs: boolean;
  serverId: string;
  onSort: (key: UnitSortKey) => void;
  onSelect: (unit: Unit) => void;
  onVerb: (unit: Unit, verb: UnitVerb) => void;
}) {
  return (
    <div className={cn("rounded-md border", stale && "opacity-60")}>
      <Table>
        <TableHeader>
          <TableRow>
            {COLUMNS.map((column) => {
              if (column.key === null) return <TableHead key={column.title}>{column.title}</TableHead>;
              const key = column.key;
              const sorted = view.sort === key;
              const Arrow = view.dir === "asc" ? ArrowUp : ArrowDown;
              return (
                <TableHead
                  key={key}
                  aria-sort={sorted ? (view.dir === "asc" ? "ascending" : "descending") : "none"}
                  className={cn(column.numeric && "text-right")}
                >
                  <button
                    type="button"
                    className="inline-flex items-center gap-1 hover:text-foreground"
                    onClick={() => onSort(key)}
                  >
                    {column.title}
                    {sorted && <Arrow aria-hidden className="size-3.5" />}
                  </button>
                </TableHead>
              );
            })}
            <TableHead aria-label="Actions" className="w-10" />
          </TableRow>
        </TableHeader>
        <TableBody>
          {units.length === 0 && (
            <TableRow>
              <TableCell colSpan={COLUMNS.length + 1} className="py-6 text-center text-muted-foreground">
                No units to show.
              </TableCell>
            </TableRow>
          )}
          {units.map((unit) => {
            const isSelected = unit.unit === selected;
            return (
              <TableRow
                key={unit.unit}
                aria-selected={isSelected}
                data-state={isSelected ? "selected" : undefined}
                tabIndex={0}
                className="cursor-pointer focus-visible:bg-muted/50 focus-visible:outline-none"
                onClick={() => onSelect(unit)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelect(unit);
                  }
                }}
              >
                <TableCell className="font-mono">{unit.unit}</TableCell>
                <TableCell className="max-w-[24rem] truncate" title={unit.description}>
                  {unit.description}
                </TableCell>
                <TableCell>
                  <Badge variant="outline" className={TONE_CLASSES[unitTone(unit.state)]}>
                    {unit.state}
                  </Badge>
                </TableCell>
                <TableCell>{unit.enabled || DASH}</TableCell>
                <TableCell className="text-right tabular-nums">{formatBytes(unit.memory_bytes)}</TableCell>
                <TableCell>{unit.since === null ? DASH : formatStarted(unit.since)}</TableCell>
                <TableCell>
                  <UnitMenu
                    serverId={serverId}
                    unit={unit}
                    canManage={canManage}
                    canViewLogs={canViewLogs}
                    onVerb={(verb) => onVerb(unit, verb)}
                  />
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}
