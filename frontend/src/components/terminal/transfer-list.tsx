"use client";

import { useCallback, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { fileErrorText } from "@/lib/terminal/files";
import type { TransferItem, Transfers } from "@/lib/terminal/transfers";
import { cn } from "@/lib/utils";

function percent(item: TransferItem): number {
  if (item.state === "done") return 100;
  return item.total > 0 ? Math.min(100, Math.round((item.loaded / item.total) * 100)) : 0;
}

/** The uploads of a terminal, under its Files panel: progress, Cancel while running, Dismiss once ended. */
export function TransferList({ transfers }: { transfers: Transfers }) {
  const items = useSyncExternalStore(
    useCallback((listener: () => void) => transfers.subscribe(listener), [transfers]),
    () => transfers.snapshot(),
    () => transfers.snapshot(),
  );
  if (items.length === 0) return null;

  return (
    <ul aria-label="Transfers" className="space-y-2 text-sm">
      {items.map((item) => {
        const value = percent(item);
        const running = item.state === "running";
        return (
          <li key={item.id} className="space-y-1 rounded-md border px-3 py-2">
            <div className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate font-mono">{item.name}</span>
              {running ? (
                <Button
                  variant="outline"
                  size="sm"
                  aria-label={`Cancel ${item.name}`}
                  onClick={() => transfers.cancel(item.id)}
                >
                  Cancel
                </Button>
              ) : (
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={`Dismiss ${item.name}`}
                  onClick={() => transfers.dismiss(item.id)}
                >
                  Dismiss
                </Button>
              )}
            </div>
            <div
              role="progressbar"
              aria-label={item.name}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={value}
              className="h-1.5 overflow-hidden rounded-full bg-muted"
            >
              <div
                className={cn("h-full", item.state === "failed" ? "bg-destructive" : "bg-primary")}
                style={{ width: `${value}%` }}
              />
            </div>
            {item.state === "done" && <p className="text-muted-foreground">Uploaded.</p>}
            {(item.state === "failed" || item.state === "cancelled") && (
              <p className={item.state === "failed" ? "text-destructive" : "text-muted-foreground"}>
                {fileErrorText(item.detail ?? "error")}
              </p>
            )}
          </li>
        );
      })}
    </ul>
  );
}
