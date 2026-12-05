"use client";

import { Ellipsis } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ACTION_ORDER, ACTIONS, type Action } from "@/lib/processes/actions";

/**
 * The "⋯" menu of one table row, with every action on that process. It is disabled, with the reason as its title,
 * when no action can be taken; a click on it never selects the row.
 */
export function RowMenu({ name, blocked, onAction }: {
  name: string;
  /** Why no action can be taken, or null. */
  blocked: string | null;
  onAction: (action: Action) => void;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={`Actions for ${name}`}
          title={blocked ?? undefined}
          disabled={blocked !== null}
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <Ellipsis aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {ACTION_ORDER.map((action) => (
          <DropdownMenuItem
            key={action}
            variant={action === "TERM" || action === "KILL" ? "destructive" : "default"}
            onSelect={() => onAction(action)}
          >
            {ACTIONS[action].button}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
