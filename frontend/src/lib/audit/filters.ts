/** The Audit page's filters, kept in the address so a view can be shared as a link. */

export type AuditView = "timeline" | "approvals" | "human" | "ai" | "sessions";
export type RangeName = "1h" | "today" | "7d" | "custom";
export type Outcome = "ran" | "failed" | "rejected" | "expired" | "waiting";
export type ActorType = "human" | "agent" | "system";
export type Result = "success" | "failure" | "error";

export type AuditFilters = {
  range: RangeName;
  since: string | null;
  until: string | null;
  q: string;
  actor_type: ActorType | null;
  actor: string | null;
  for: string | null;
  person: string | null;
  category: string | null;
  action: string | null;
  server: string | null;
  group: string | null;
  tag: string | null;
  result: Result | null;
  risk: string | null;
  session: string | null;
  ip: string | null;
  outcome: Outcome | null;
};

export const DEFAULT_FILTERS: AuditFilters = {
  range: "7d",
  since: null,
  until: null,
  q: "",
  actor_type: null,
  actor: null,
  for: null,
  person: null,
  category: null,
  action: null,
  server: null,
  group: null,
  tag: null,
  result: null,
  risk: null,
  session: null,
  ip: null,
  outcome: null,
};

/** Every filter, in the order the address writes them. */
export const FILTER_KEYS = Object.keys(DEFAULT_FILTERS) as (keyof AuditFilters)[];

const RANGES: readonly RangeName[] = ["1h", "today", "7d", "custom"];
const ACTOR_TYPES: readonly ActorType[] = ["human", "agent", "system"];
const RESULTS: readonly Result[] = ["success", "failure", "error"];
const RISKS: readonly string[] = ["platform_read", "server_read", "change", "destructive", "forbidden"];
const OUTCOMES: readonly Outcome[] = ["ran", "failed", "rejected", "expired", "waiting"];
/** The ranges the browser turns into instants itself, so neither the address nor a saved view keeps them. */
const RELATIVE: readonly RangeName[] = ["1h", "today", "7d"];

function oneOf<T extends string>(value: string | null, known: readonly T[]): T | null {
  return value !== null && (known as readonly string[]).includes(value) ? (value as T) : null;
}

function instant(value: string | null): string | null {
  return value !== null && value !== "" && !Number.isNaN(Date.parse(value)) ? value : null;
}

/** The filters of an address: a value the page does not know, or a blank one, is dropped. */
export function filtersFrom(params: URLSearchParams): AuditFilters {
  const text = (key: string) => params.get(key) || null;
  return {
    range: oneOf(params.get("range"), RANGES) ?? DEFAULT_FILTERS.range,
    since: instant(params.get("since")),
    until: instant(params.get("until")),
    q: params.get("q") ?? "",
    actor_type: oneOf(params.get("actor_type"), ACTOR_TYPES),
    actor: text("actor"),
    for: text("for"),
    person: text("person"),
    category: text("category"),
    action: text("action"),
    server: text("server"),
    group: text("group"),
    tag: text("tag"),
    result: oneOf(params.get("result"), RESULTS),
    risk: oneOf(params.get("risk"), RISKS),
    session: text("session"),
    ip: text("ip"),
    outcome: oneOf(params.get("outcome"), OUTCOMES),
  };
}

/** The address of the filters: every default left out, the rest in the order of FILTER_KEYS. */
export function addressOf(f: AuditFilters): URLSearchParams {
  const params = new URLSearchParams();
  for (const key of FILTER_KEYS) {
    const value = f[key];
    if (value !== null && value !== "" && value !== DEFAULT_FILTERS[key]) params.set(key, value);
  }
  return params;
}

/** The filters of an address and nothing else, written as addressOf writes them. */
export function filterAddressOf(address: string): string {
  return addressOf(filtersFrom(new URLSearchParams(address))).toString();
}

function localMidnight(now: Date): Date {
  return new Date(now.getFullYear(), now.getMonth(), now.getDate());
}

/**
 * The query string of a search: the fixed filters win over the person's. "Today" sends since = local midnight and
 * until = now; a custom range sends its two instants; a relative range goes by its name alone.
 */
export function apiQuery(f: AuditFilters, fixed: Partial<AuditFilters>, now: Date = new Date()): URLSearchParams {
  const merged: AuditFilters = { ...f, ...fixed };
  const params = new URLSearchParams();
  params.set("range", merged.range);
  if (merged.range === "today") {
    params.set("since", localMidnight(now).toISOString());
    params.set("until", now.toISOString());
  } else if (merged.range === "custom") {
    if (merged.since !== null) params.set("since", merged.since);
    if (merged.until !== null) params.set("until", merged.until);
  }
  for (const key of FILTER_KEYS) {
    if (key === "range" || key === "since" || key === "until") continue;
    const value = merged[key];
    if (value !== null && value !== "") params.set(key, value);
  }
  return params;
}

/**
 * Whether two sets of filters are the same: an instant by the moment it names, as the browser and the server write
 * the same one differently ("…:00.000Z" and "…:00Z").
 */
export function sameFilters(a: AuditFilters, b: AuditFilters): boolean {
  return FILTER_KEYS.every((key) => {
    const x = a[key];
    const y = b[key];
    if ((key === "since" || key === "until") && x !== null && y !== null) return Date.parse(x) === Date.parse(y);
    return x === y;
  });
}

/** The filters as a saved view keeps them: those set, the range always, and a relative range without instants. */
export function savedFilters(f: AuditFilters): Record<string, string> {
  const saved: Record<string, string> = {};
  for (const key of FILTER_KEYS) {
    const value = f[key];
    if (value === null || value === "") continue;
    if ((key === "since" || key === "until") && RELATIVE.includes(f.range)) continue;
    saved[key] = value;
  }
  return saved;
}
