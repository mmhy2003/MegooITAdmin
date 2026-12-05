"use client";

import { Ellipsis } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { encodeSource } from "@/lib/logs/sources";
import { UNIT_VERB_TEXTS, UNIT_VERBS, unitVerbsAllowed, type UnitVerb } from "@/lib/units/actions";
import type { Unit } from "@/lib/units/listing";

/** The server's Logs tab, following one unit's journal. */
export function unitLogsHref(serverId: string, unit: string): string {
  const src = encodeSource({ kind: "journal", server_id: serverId, unit, priority: null, this_boot: false });
  return `/servers/${serverId}?tab=logs&src=${encodeURIComponent(src)}`;
}

/**
 * The "⋯" menu of one unit's row: the verbs that apply to it with Manage services and containers, and its journal on
 * the Logs tab with View logs. Without either there is no menu; a click on it never selects the row.
 */
export function UnitMenu({ serverId, unit, canManage, canViewLogs, onVerb }: {
  serverId: string;
  unit: Unit;
  canManage: boolean;
  canViewLogs: boolean;
  onVerb: (verb: UnitVerb) => void;
}) {
  if (!canManage && !canViewLogs) return null;
  const allowed = unitVerbsAllowed(unit);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={`Actions for ${unit.unit}`}
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <Ellipsis aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {canManage &&
          UNIT_VERBS.map((verb) => (
            <DropdownMenuItem
              key={verb}
              variant={UNIT_VERB_TEXTS[verb].destructive ? "destructive" : "default"}
              disabled={!allowed[verb]}
              onSelect={() => onVerb(verb)}
            >
              {UNIT_VERB_TEXTS[verb].button}
            </DropdownMenuItem>
          ))}
        {canManage && canViewLogs && <DropdownMenuSeparator />}
        {canViewLogs && (
          <DropdownMenuItem asChild>
            <Link href={unitLogsHref(serverId, unit.unit)}>Open in Logs</Link>
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
