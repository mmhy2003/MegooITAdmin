"use client";

import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, ArrowUp, Lock } from "lucide-react";
import { useRef, type ReactNode } from "react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { formatCpu, formatRss, formatStarted, labelText, PROTECTION_TEXT, stateText } from "@/lib/processes/format";
import type { ProcessRow, Protection } from "@/lib/processes/socket";
import { keyOf, type SortKey, type ViewRow, type ViewState } from "@/lib/processes/view";
import { cn } from "@/lib/utils";

const ROW_HEIGHT = 32;

/** The columns in order; numbers are right-aligned. */
const COLUMNS: readonly { key: SortKey; title: string; numeric?: boolean }[] = [
  { key: "pid", title: "PID", numeric: true },
  { key: "name", title: "Name" },
  { key: "user", title: "User" },
  { key: "label", title: "Belongs to" },
  { key: "cpu", title: "CPU", numeric: true },
  { key: "rss", title: "Memory", numeric: true },
  { key: "state", title: "State" },
  { key: "threads", title: "Threads", numeric: true },
  { key: "started", title: "Started" },
  { key: "cmdline", title: "Command line" },
];

const CELL = "h-8 px-3 whitespace-nowrap";
// The row menu's column stays in view while the table scrolls sideways.
const STICKY = "sticky right-0 bg-background";

function ProtectedLock({ protection }: { protection: Protection }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span role="img" aria-label="Protected" tabIndex={0} className="ml-1.5 inline-flex align-middle">
          <Lock aria-hidden className="size-3.5 text-muted-foreground" />
        </span>
      </TooltipTrigger>
      <TooltipContent>{PROTECTION_TEXT[protection]}</TooltipContent>
    </Tooltip>
  );
}

/**
 * A server's processes as a virtualised table: header buttons sort it, a click selects a row. In a tree, Name is
 * indented by depth and a parent shown only for a matching child is dimmed. The last, sticky column holds the row menu.
 */
export function ProcessTable({ rows, view, onSort, memoryTotal, selected, onSelect, empty, menu }: {
  rows: ViewRow[];
  view: ViewState;
  onSort: (key: SortKey) => void;
  memoryTotal: number;
  selected: string | null;
  onSelect: (key: string) => void;
  /** Shown in place of the rows when there are none. */
  empty: string;
  /** The row menu of a process, when the person may act on processes. */
  menu?: (row: ProcessRow) => ReactNode;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  // The React Compiler is off, and the virtualizer is used only in this component, never passed to a memoised one.
  // eslint-disable-next-line react-hooks/incompatible-library
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    getItemKey: (i) => keyOf(rows[i].row),
    overscan: 20,
  });
  const items = virtualizer.getVirtualItems();
  const before = items[0]?.start ?? 0;
  const after = virtualizer.getTotalSize() - (items.at(-1)?.end ?? 0);
  const now = Date.now();

  return (
    <TooltipProvider>
      <div ref={scrollRef} data-virtual-scroll className="h-[70vh] min-h-64 overflow-auto rounded-md border">
        <table className="w-full text-sm">
          <thead className="sticky top-0 z-10 bg-background">
            <tr className="border-b">
              {COLUMNS.map((column) => {
                const sorted = view.sort === column.key;
                const Arrow = view.dir === "asc" ? ArrowUp : ArrowDown;
                return (
                  <th
                    key={column.key}
                    aria-sort={sorted ? (view.dir === "asc" ? "ascending" : "descending") : "none"}
                    className={cn("h-9 px-3 font-medium whitespace-nowrap", column.numeric ? "text-right" : "text-left")}
                  >
                    <button
                      type="button"
                      className="inline-flex items-center gap-1 hover:text-foreground"
                      onClick={() => onSort(column.key)}
                    >
                      {column.title}
                      {sorted && <Arrow aria-hidden className="size-3.5" />}
                    </button>
                  </th>
                );
              })}
              <th aria-label="Actions" className={cn("h-9 w-10 px-3", STICKY)} />
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr>
                <td colSpan={COLUMNS.length + 1} className="px-3 py-6 text-center text-muted-foreground">
                  {empty}
                </td>
              </tr>
            )}
            {before > 0 && <tr aria-hidden style={{ height: `${before}px` }} />}
            {items.map((item) => {
              const { row, depth, ancestorOnly } = rows[item.index];
              const key = keyOf(row);
              const memory = formatRss(row.rss, memoryTotal);
              const isSelected = key === selected;
              return (
                <tr
                  key={item.key}
                  aria-selected={isSelected}
                  data-ancestor={ancestorOnly || undefined}
                  tabIndex={0}
                  className={cn(
                    "cursor-pointer border-b hover:bg-muted/50 focus-visible:bg-muted/50 focus-visible:outline-none",
                    isSelected && "bg-muted",
                    ancestorOnly && "text-muted-foreground",
                  )}
                  onClick={() => onSelect(key)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onSelect(key);
                    }
                  }}
                >
                  <td className={cn(CELL, "text-right font-mono tabular-nums")}>{row.pid}</td>
                  <td className={CELL}>
                    <span className="inline-block" style={{ paddingLeft: `${depth}rem` }}>
                      {row.name}
                    </span>
                    {row.protected !== null && <ProtectedLock protection={row.protected} />}
                  </td>
                  <td className={CELL}>{row.user}</td>
                  <td className={CELL}>{labelText(row.label)}</td>
                  <td className={cn(CELL, "text-right tabular-nums")}>{formatCpu(row.cpu)}</td>
                  <td className={cn(CELL, "text-right tabular-nums")}>
                    <span>{memory.size}</span> <span className="text-muted-foreground">{memory.percent}</span>
                  </td>
                  <td className={CELL}>{stateText(row.state)}</td>
                  <td className={cn(CELL, "text-right tabular-nums")}>{row.threads}</td>
                  <td className={CELL}>{formatStarted(row.started_at, now)}</td>
                  <td className={cn(CELL, "max-w-[32rem] truncate font-mono text-xs")} title={row.cmdline}>
                    {row.cmdline}
                  </td>
                  <td className={cn(CELL, STICKY)}>{menu?.(row)}</td>
                </tr>
              );
            })}
            {after > 0 && <tr aria-hidden style={{ height: `${after}px` }} />}
          </tbody>
        </table>
      </div>
    </TooltipProvider>
  );
}
