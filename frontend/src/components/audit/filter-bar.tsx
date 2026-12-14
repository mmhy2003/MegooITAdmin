"use client";

import { RefreshCw, SlidersHorizontal, XIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { RISK, riskOf } from "@/lib/assistant/risk";
import type { AuditOptions } from "@/lib/audit/api";
import {
  type ActorType,
  type AuditFilters,
  DEFAULT_FILTERS,
  type Outcome,
  type RangeName,
  type Result,
} from "@/lib/audit/filters";
import { ACTOR_LABELS, OUTCOME_LABELS, RANGE_LABELS, RESULT_LABELS, categoryLabel, shortId } from "@/lib/audit/format";

/** A Select item cannot hold "", so "everything" has its own value. */
const ALL = "__all__";

type Choice = { value: string; label: string };
type ChoiceGroup = { label?: string; items: Choice[] };

/** The filters a chip names; the range is shown by its own picker instead. */
type ChipKey = Exclude<keyof AuditFilters, "range" | "since" | "until">;

const FILTER_NAMES: Record<ChipKey, string> = {
  q: "Search",
  actor_type: "Actor type",
  actor: "Actor",
  for: "On behalf of",
  person: "Person",
  category: "Category",
  action: "Action",
  server: "Server",
  group: "Group",
  tag: "Tag",
  result: "Result",
  risk: "Risk",
  session: "Session",
  ip: "Address",
  outcome: "Outcome",
};

const CHIP_KEYS = Object.keys(FILTER_NAMES) as ChipKey[];

function choices<T extends string>(labels: Record<T, string>): Choice[] {
  return (Object.keys(labels) as T[]).map((value) => ({ value, label: labels[value] }));
}

/** Names as actor choices: `<kind>:<name>`. */
function named(kind: string, names: string[] | undefined): Choice[] {
  return (names ?? []).map((name) => ({ value: `${kind}:${name}`, label: name }));
}

function personName(id: string, options: AuditOptions | null): string {
  return options?.people.find((p) => p.id === id)?.name ?? id;
}

/** How a chip names a filter's value: by the name the pickers show for it. */
function valueLabel(key: ChipKey, value: string, options: AuditOptions | null): string {
  switch (key) {
    case "actor": {
      const [kind, ...rest] = value.split(":");
      const name = rest.join(":");
      return kind === "user" ? personName(name, options) : name || value;
    }
    case "for":
    case "person":
      return personName(value, options);
    case "category":
      return categoryLabel(value, options);
    case "server":
      return options?.servers.find((s) => s.id === value)?.name ?? value;
    case "group":
      return options?.groups.find((g) => g.id === value)?.name ?? value;
    case "actor_type":
      return ACTOR_LABELS[value as ActorType] ?? value;
    case "result":
      return RESULT_LABELS[value as Result] ?? value;
    case "risk":
      return riskOf(value).label;
    case "outcome":
      return OUTCOME_LABELS[value as Outcome] ?? value;
    case "session":
      return shortId(value);
    default:
      return value;
  }
}

/** An instant as a `datetime-local` input shows it: local time, to the minute. */
function localInput(iso: string | null): string {
  if (iso === null) return "";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function FilterSelect({
  label,
  allLabel,
  value,
  groups,
  onValue,
}: {
  label: string;
  allLabel: string;
  value: string | null;
  groups: ChoiceGroup[];
  onValue: (value: string | null) => void;
}) {
  return (
    <Select value={value ?? ALL} onValueChange={(v) => onValue(v === ALL ? null : v)}>
      <SelectTrigger aria-label={label} className="w-40">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>{allLabel}</SelectItem>
        {groups.map((group, i) =>
          group.items.length === 0 ? null : (
            <SelectGroup key={group.label ?? i}>
              {group.label && <SelectLabel>{group.label}</SelectLabel>}
              {group.items.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectGroup>
          ),
        )}
      </SelectContent>
    </Select>
  );
}

/**
 * The Audit filters: a range, the search text, six filters in view and five behind "More filters", the active ones
 * as chips, and Refresh. A filter the view fixes is not shown.
 */
export function FilterBar({
  filters,
  options,
  fixed,
  onChange,
  onRefresh,
  children,
}: {
  filters: AuditFilters;
  options: AuditOptions | null;
  fixed: Partial<AuditFilters>;
  onChange: (filters: AuditFilters) => void;
  onRefresh: () => void;
  children?: ReactNode;
}) {
  const shown = (key: keyof AuditFilters) => !(key in fixed);
  const set = (key: keyof AuditFilters, value: string | null) => onChange({ ...filters, [key]: value });
  const select = (key: ChipKey, label: string, allLabel: string, groups: ChoiceGroup[]) =>
    shown(key) && (
      <FilterSelect
        label={label}
        allLabel={allLabel}
        value={filters[key]}
        groups={groups}
        onValue={(value) => set(key, value)}
      />
    );

  const people = options?.people ?? [];
  const chips = CHIP_KEYS.filter((key) => {
    const value = filters[key];
    return shown(key) && value !== null && value !== "" && value !== DEFAULT_FILTERS[key];
  });

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        {shown("range") && (
          <Select
            value={filters.range}
            onValueChange={(range) => onChange({ ...filters, range: range as RangeName, since: null, until: null })}
          >
            <SelectTrigger aria-label="Range" className="w-36">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {choices(RANGE_LABELS).map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        {shown("range") && filters.range === "custom" && (
          <>
            <Label className="flex items-center gap-1">
              From
              <Input
                type="datetime-local"
                className="w-52"
                value={localInput(filters.since)}
                onChange={(e) => set("since", e.target.value === "" ? null : new Date(e.target.value).toISOString())}
              />
            </Label>
            <Label className="flex items-center gap-1">
              To
              <Input
                type="datetime-local"
                className="w-52"
                value={localInput(filters.until)}
                onChange={(e) => set("until", e.target.value === "" ? null : new Date(e.target.value).toISOString())}
              />
            </Label>
          </>
        )}
        {shown("q") && (
          <Input
            key={filters.q}
            type="search"
            aria-label="Search"
            placeholder="Search commands, reasons, paths…"
            className="w-64"
            defaultValue={filters.q}
            onKeyDown={(e) => {
              if (e.key === "Enter") onChange({ ...filters, q: e.currentTarget.value.trim() });
            }}
          />
        )}
        {select("actor_type", "Actor type", "All actor types", [{ items: choices(ACTOR_LABELS) }])}
        {select("actor", "Actor", "All actors", [
          { label: "People", items: people.map((p) => ({ value: `user:${p.id}`, label: p.name })) },
          { label: "Agent profiles", items: named("profile", options?.profiles) },
          { label: "Models", items: named("model", options?.models) },
          { label: "System", items: named("system", options?.systems) },
        ])}
        {select("category", "Category", "All categories", [
          { items: (options?.categories ?? []).map((c) => ({ value: c.key, label: c.label })) },
        ])}
        {select("server", "Server", "All servers", [
          { items: (options?.servers ?? []).map((s) => ({ value: s.id, label: s.name })) },
        ])}
        {select("result", "Result", "All results", [{ items: choices(RESULT_LABELS) }])}
        {select("risk", "Risk", "All risks", [
          { items: (Object.keys(RISK) as (keyof typeof RISK)[]).map((k) => ({ value: k, label: RISK[k].label })) },
        ])}
        <Popover>
          <PopoverTrigger asChild>
            <Button variant="outline">
              <SlidersHorizontal aria-hidden />
              More filters
            </Button>
          </PopoverTrigger>
          <PopoverContent align="start" className="flex w-80 flex-col gap-2" aria-label="More filters">
            {select("for", "On behalf of", "Anyone", [
              { items: people.map((p) => ({ value: p.id, label: p.name })) },
            ])}
            {select("action", "Action", "All actions", [
              { items: (options?.actions ?? []).map((a) => ({ value: a, label: a })) },
            ])}
            {select("group", "Group", "All groups", [
              { items: (options?.groups ?? []).map((g) => ({ value: g.id, label: g.name })) },
            ])}
            {select("tag", "Tag", "All tags", [{ items: (options?.tags ?? []).map((t) => ({ value: t, label: t })) }])}
            {shown("ip") && (
              <Input
                key={filters.ip ?? ""}
                aria-label="Address"
                placeholder="Address or network, Enter to apply"
                defaultValue={filters.ip ?? ""}
                onKeyDown={(e) => {
                  if (e.key === "Enter") set("ip", e.currentTarget.value.trim() || null);
                }}
              />
            )}
          </PopoverContent>
        </Popover>
        {children}
        <Button variant="outline" onClick={onRefresh}>
          <RefreshCw aria-hidden />
          Refresh
        </Button>
      </div>
      {chips.length > 0 && (
        <ul aria-label="Active filters" className="flex flex-wrap gap-2">
          {chips.map((key) => {
            const text = `${FILTER_NAMES[key]}: ${valueLabel(key, filters[key] as string, options)}`;
            return (
              <li key={key} className="flex items-center gap-1 rounded-full border border-cyan px-2 py-0.5 text-xs">
                {text}
                <button
                  type="button"
                  aria-label={`Remove ${text}`}
                  className="rounded-full hover:text-pink-ink"
                  onClick={() => set(key, DEFAULT_FILTERS[key])}
                >
                  <XIcon className="size-3" aria-hidden />
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
