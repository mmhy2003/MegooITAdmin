import { ENTRY_TYPES, type EntryType } from "@/lib/kb/api";

/** The Knowledge base page's tab and filters, kept in the address so a view can be shared as a link. */

export type KbView = "entries" | "review";
export type StateFilter = "verified" | "unreviewed" | "stale";

export type KbFilters = {
  q?: string;
  type?: EntryType;
  state?: StateFilter;
  group?: string;
  server?: string;
  tag?: string;
};

/** Every filter, in the order the address writes them. */
const FILTER_KEYS = ["q", "type", "state", "group", "server", "tag"] as const;
const STATES: readonly StateFilter[] = ["verified", "unreviewed", "stale"];

function oneOf<T extends string>(value: string | null, known: readonly T[]): T | undefined {
  return value !== null && (known as readonly string[]).includes(value) ? (value as T) : undefined;
}

/** The filters of an address: a blank value, or a type or state the page does not know, is dropped. */
export function filtersOf(params: URLSearchParams): KbFilters {
  const read: KbFilters = {
    q: params.get("q") || undefined,
    type: oneOf(params.get("type"), ENTRY_TYPES),
    state: oneOf(params.get("state"), STATES),
    group: params.get("group") || undefined,
    server: params.get("server") || undefined,
    tag: params.get("tag") || undefined,
  };
  return Object.fromEntries(Object.entries(read).filter(([, value]) => value !== undefined));
}

/** The query string of a view and its filters: the view first unless it is entries, then the filters set. */
export function queryOf(view: KbView, f: KbFilters): string {
  const params = new URLSearchParams();
  if (view !== "entries") params.set("view", view);
  for (const key of FILTER_KEYS) {
    const value = f[key];
    if (value) params.set(key, value);
  }
  return params.toString();
}

/** The tab of an address: the review queue only for a person who may review, else the entries. */
export function viewOf(value: string | null, canReview: boolean): KbView {
  return value === "review" && canReview ? "review" : "entries";
}
