"use client";

import { useId, useState } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { Server } from "@/lib/servers";

type Props = {
  servers: Server[];
  /** The secret's group, whose servers only are offered; null for a platform secret, which may go on any server. */
  groupId: string | null;
  selected: string[];
  onChange: (ids: string[]) => void;
};

/** The servers a secret may be allowed on, with a filter; grouped by group for a platform secret. */
export function ServerChecklist({ servers, groupId, selected, onChange }: Props) {
  const id = useId();
  const [filter, setFilter] = useState("");
  const needle = filter.trim().toLowerCase();
  const shown = servers.filter(
    (s) =>
      (groupId === null || s.group_id === groupId) &&
      (s.name.toLowerCase().includes(needle) || s.address.toLowerCase().includes(needle)),
  );
  const inGroup = groupId === null ? servers : servers.filter((s) => s.group_id === groupId);

  function toggle(serverId: string, checked: boolean) {
    onChange(checked ? [...selected, serverId] : selected.filter((s) => s !== serverId));
  }

  function items(list: Server[]) {
    return list.map((s) => (
      <div key={s.id} className="flex items-center gap-2">
        <Checkbox
          id={`${id}-${s.id}`}
          aria-label={s.name}
          checked={selected.includes(s.id)}
          onCheckedChange={(checked) => toggle(s.id, checked === true)}
        />
        <Label htmlFor={`${id}-${s.id}`} className="font-normal">
          {s.name} <span className="text-muted-foreground">{s.address}</span>
        </Label>
      </div>
    ));
  }

  if (inGroup.length === 0) return <p className="text-sm text-muted-foreground">No servers in this group yet.</p>;

  const groups = [...new Set(shown.map((s) => s.group_name))].sort((a, b) => a.localeCompare(b));
  return (
    <div className="space-y-3">
      <Input
        aria-label="Filter servers"
        placeholder="Filter"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      />
      <div className="max-h-56 space-y-3 overflow-y-auto">
        {groupId !== null
          ? items(shown)
          : groups.map((name, i) => (
              <div key={name} role="group" aria-labelledby={`${id}-group-${i}`} className="space-y-2">
                <h3 id={`${id}-group-${i}`} className="text-sm font-medium">
                  {name}
                </h3>
                {items(shown.filter((s) => s.group_name === name))}
              </div>
            ))}
      </div>
    </div>
  );
}
