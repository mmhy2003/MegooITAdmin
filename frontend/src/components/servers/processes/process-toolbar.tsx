"use client";

import { Lock, Pause, Play, Search } from "lucide-react";
import { useId, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import type { ViewState } from "@/lib/processes/view";

function Toggle({ pressed, onClick, children }: { pressed: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <Button size="sm" variant={pressed ? "default" : "outline"} aria-pressed={pressed} onClick={onClick}>
      {children}
    </Button>
  );
}

/**
 * The Processes tab's settings: the search (`text`, which the tab hands on to the address after typing stops), flat or
 * tree, the kernel-threads switch, Pause, the feed's status and, for someone who may edit them, the group's protected
 * names.
 */
export function ProcessToolbar({ view, text, onText, onView, paused, onPause, status, onProtectedNames }: {
  view: ViewState;
  text: string;
  onText: (text: string) => void;
  onView: (next: ViewState) => void;
  paused: boolean;
  onPause: (paused: boolean) => void;
  status: string;
  /** Opens the protected names of the server's group; without it the button is not shown. */
  onProtectedNames?: () => void;
}) {
  const kernelId = useId();
  return (
    <div className="flex flex-wrap items-center gap-2">
      <div className="relative min-w-60 flex-1">
        <Search aria-hidden className="absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input
          type="search"
          aria-label="Search processes"
          placeholder="Search by name, user, label, command line or PID"
          className="pl-8"
          value={text}
          onChange={(e) => onText(e.target.value)}
        />
      </div>
      <div className="flex items-center gap-1" role="group" aria-label="Layout">
        <Toggle pressed={!view.tree} onClick={() => onView({ ...view, tree: false })}>
          Flat
        </Toggle>
        <Toggle pressed={view.tree} onClick={() => onView({ ...view, tree: true })}>
          Tree
        </Toggle>
      </div>
      <div className="flex items-center gap-2">
        <Switch id={kernelId} checked={view.kernel} onCheckedChange={(kernel) => onView({ ...view, kernel })} />
        <Label htmlFor={kernelId}>Kernel threads</Label>
      </div>
      <Button size="sm" variant="outline" onClick={() => onPause(!paused)}>
        {paused ? <Play aria-hidden /> : <Pause aria-hidden />}
        {paused ? "Resume" : "Pause"}
      </Button>
      {onProtectedNames && (
        <Button size="sm" variant="outline" onClick={onProtectedNames}>
          <Lock aria-hidden />
          Protected names
        </Button>
      )}
      <span role="status" className="text-sm text-muted-foreground">
        {status}
      </span>
    </div>
  );
}
