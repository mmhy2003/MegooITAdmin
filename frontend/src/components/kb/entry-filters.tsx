"use client";

import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { ServerGroup } from "@/lib/access";
import { ENTRY_TYPES, type EntryType } from "@/lib/kb/api";
import type { KbFilters, StateFilter } from "@/lib/kb/filters";
import { TYPE_LABELS } from "@/lib/kb/format";
import type { Server } from "@/lib/servers";

type Props = {
  filters: KbFilters;
  groups: Pick<ServerGroup, "id" | "name">[];
  servers: Pick<Server, "id" | "name" | "group_id">[];
  onChange: (filters: KbFilters) => void;
};

/** A Select item cannot hold "", so "All …" has its own value. */
const ALL = "all";

const STATE_LABELS: Record<StateFilter, string> = { verified: "Verified", unreviewed: "Unreviewed", stale: "Stale" };

type Choice = { value: string; label: string };

/** Narrows the Entries tab by type, state, group, server and tag, and by a text looked for in titles and tags. */
export function EntryFilters({ filters, groups, servers, onChange }: Props) {
  const shownServers = filters.group ? servers.filter((s) => s.group_id === filters.group) : servers;

  function select(key: "type" | "state" | "group" | "server", label: string, all: string, choices: Choice[]) {
    return (
      <Select
        value={filters[key] ?? ALL}
        onValueChange={(value) => {
          const chosen = value === ALL ? undefined : value;
          // Another group's server would match nothing, so a new group drops it.
          onChange(key === "group" ? { ...filters, group: chosen, server: undefined } : { ...filters, [key]: chosen });
        }}
      >
        <SelectTrigger aria-label={label} className="w-44">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL}>{all}</SelectItem>
          {choices.map((c) => (
            <SelectItem key={c.value} value={c.value}>
              {c.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    );
  }

  function text(key: "q" | "tag", value: string) {
    onChange({ ...filters, [key]: value.trim() || undefined });
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <Input
        key={`q:${filters.q ?? ""}`}
        type="search"
        aria-label="Search"
        placeholder="Search titles and tags…"
        className="w-64"
        defaultValue={filters.q}
        onKeyDown={(e) => {
          if (e.key === "Enter") text("q", e.currentTarget.value);
        }}
      />
      {select(
        "type",
        "Type",
        "All types",
        ENTRY_TYPES.map((t: EntryType) => ({ value: t, label: TYPE_LABELS[t] })),
      )}
      {select(
        "state",
        "State",
        "All states",
        (Object.keys(STATE_LABELS) as StateFilter[]).map((s) => ({ value: s, label: STATE_LABELS[s] })),
      )}
      {select(
        "group",
        "Group",
        "All groups",
        groups.map((g) => ({ value: g.id, label: g.name })),
      )}
      {select(
        "server",
        "Server",
        "All servers",
        shownServers.map((s) => ({ value: s.id, label: s.name })),
      )}
      <Input
        key={`tag:${filters.tag ?? ""}`}
        aria-label="Tag"
        placeholder="Tag"
        className="w-36"
        defaultValue={filters.tag}
        onKeyDown={(e) => {
          if (e.key === "Enter") text("tag", e.currentTarget.value);
        }}
      />
    </div>
  );
}
