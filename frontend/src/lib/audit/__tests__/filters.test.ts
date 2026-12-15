import { describe, expect, it } from "vitest";
import {
  DEFAULT_FILTERS,
  FILTER_KEYS,
  addressOf,
  apiQuery,
  filterAddressOf,
  filtersFrom,
  sameFilters,
  savedFilters,
  type AuditFilters,
} from "@/lib/audit/filters";

const SERVER = "6f0c2b1e-0000-4000-8000-000000000001";
const PERSON = "6f0c2b1e-0000-4000-8000-000000000002";

describe("filtersFrom and addressOf", () => {
  it("reads an empty address as the defaults and writes the defaults as an empty address", () => {
    expect(filtersFrom(new URLSearchParams())).toEqual(DEFAULT_FILTERS);
    expect(addressOf(DEFAULT_FILTERS).toString()).toBe("");
  });

  it("defaults to the last 7 days with nothing else set", () => {
    expect(DEFAULT_FILTERS.range).toBe("7d");
    expect(DEFAULT_FILTERS.q).toBe("");
    for (const key of FILTER_KEYS) {
      if (key !== "range" && key !== "q") expect(DEFAULT_FILTERS[key]).toBeNull();
    }
  });

  it("round-trips every filter in the order of FILTER_KEYS, leaving the defaults out", () => {
    const f: AuditFilters = {
      ...DEFAULT_FILTERS,
      range: "custom",
      since: "2026-12-01T00:00:00.000Z",
      until: "2026-12-02T00:00:00.000Z",
      q: "df -h",
      actor_type: "agent",
      actor: "profile:Ops",
      for: PERSON,
      category: "remote",
      result: "failure",
      risk: "destructive",
      server: SERVER,
      outcome: "rejected",
    };
    const address = addressOf(f);
    expect(filtersFrom(address)).toEqual(f);
    const order = FILTER_KEYS.filter((key) => address.has(key));
    expect([...address.keys()]).toEqual(order);
    expect(address.has("person")).toBe(false);
    expect(address.has("ip")).toBe(false);
  });

  it("leaves the default range out but writes another", () => {
    expect(addressOf({ ...DEFAULT_FILTERS, server: SERVER }).toString()).toBe(`server=${SERVER}`);
    expect(addressOf({ ...DEFAULT_FILTERS, range: "1h" }).toString()).toBe("range=1h");
  });

  it("drops values it does not know and blank ones", () => {
    const f = filtersFrom(
      new URLSearchParams(
        "range=yesterday&actor_type=robot&result=maybe&risk=spicy&outcome=lost&since=soon&server=&q=disk",
      ),
    );
    expect(f).toEqual({ ...DEFAULT_FILTERS, q: "disk" });
  });

  it("ignores keys that are not filters", () => {
    expect(filtersFrom(new URLSearchParams("view=ai&event=12&chain=3"))).toEqual(DEFAULT_FILTERS);
  });
});

describe("apiQuery", () => {
  const now = new Date(2026, 11, 15, 14, 30, 0);

  it("sends a relative range by its name alone", () => {
    const q = apiQuery({ ...DEFAULT_FILTERS, range: "1h" }, {}, now);
    expect(q.get("range")).toBe("1h");
    expect(q.has("since")).toBe(false);
    expect(q.has("until")).toBe(false);
  });

  it("sends today from local midnight until now", () => {
    const q = apiQuery({ ...DEFAULT_FILTERS, range: "today" }, {}, now);
    expect(q.get("range")).toBe("today");
    expect(q.get("since")).toBe(new Date(2026, 11, 15, 0, 0, 0).toISOString());
    expect(q.get("until")).toBe(now.toISOString());
  });

  it("sends a custom range's two instants", () => {
    const f = { ...DEFAULT_FILTERS, range: "custom" as const, since: "2026-12-01T00:00:00.000Z" };
    const q = apiQuery({ ...f, until: "2026-12-02T00:00:00.000Z" }, {}, now);
    expect(q.get("since")).toBe("2026-12-01T00:00:00.000Z");
    expect(q.get("until")).toBe("2026-12-02T00:00:00.000Z");
  });

  it("lets the fixed filters win over the person's", () => {
    const mine = { ...DEFAULT_FILTERS, actor_type: "human" as const, server: PERSON };
    const q = apiQuery(mine, { actor_type: "agent", server: SERVER });
    expect(q.get("actor_type")).toBe("agent");
    expect(q.get("server")).toBe(SERVER);
  });

  it("leaves out empty search text and filters not set", () => {
    const q = apiQuery({ ...DEFAULT_FILTERS, result: "error" }, {}, now);
    expect([...q.keys()]).toEqual(["range", "result"]);
    expect(apiQuery({ ...DEFAULT_FILTERS, q: "rm -rf" }, {}, now).get("q")).toBe("rm -rf");
  });
});

describe("filterAddressOf", () => {
  it("keeps the filters of an address and drops the rest", () => {
    expect(filterAddressOf("view=timeline&event=2&saved=v1&proposal=tc-1&range=today&risk=change")).toBe(
      "range=today&risk=change",
    );
  });
});

describe("sameFilters", () => {
  it("compares every filter", () => {
    expect(sameFilters(DEFAULT_FILTERS, { ...DEFAULT_FILTERS })).toBe(true);
    expect(sameFilters(DEFAULT_FILTERS, { ...DEFAULT_FILTERS, tag: "prod" })).toBe(false);
    expect(sameFilters({ ...DEFAULT_FILTERS, q: "a" }, { ...DEFAULT_FILTERS, q: "b" })).toBe(false);
  });

  it("compares instants by the moment they name, however they are written", () => {
    const browser = { ...DEFAULT_FILTERS, range: "custom" as const, since: "2026-12-01T09:00:00.000Z" };
    expect(sameFilters(browser, { ...browser, since: "2026-12-01T09:00:00Z" })).toBe(true);
    expect(sameFilters(browser, { ...browser, since: "2026-12-01T09:01:00Z" })).toBe(false);
    expect(sameFilters(browser, { ...browser, since: null })).toBe(false);
  });
});

describe("savedFilters", () => {
  it("saves a relative range by its name, without instants", () => {
    const f = { ...DEFAULT_FILTERS, range: "today" as const, since: "2026-12-15T00:00:00.000Z", tag: "prod" };
    expect(savedFilters({ ...f, until: "2026-12-15T10:00:00.000Z" })).toEqual({ range: "today", tag: "prod" });
    expect(savedFilters({ ...DEFAULT_FILTERS, range: "1h", since: "2026-12-15T00:00:00.000Z" })).toEqual({
      range: "1h",
    });
  });

  it("saves a custom range with its instants, and the outcome and search text when set", () => {
    const f: AuditFilters = {
      ...DEFAULT_FILTERS,
      range: "custom",
      since: "2026-12-01T00:00:00.000Z",
      until: "2026-12-02T00:00:00.000Z",
      q: "nginx",
      outcome: "waiting",
    };
    expect(savedFilters(f)).toEqual({
      range: "custom",
      since: "2026-12-01T00:00:00.000Z",
      until: "2026-12-02T00:00:00.000Z",
      q: "nginx",
      outcome: "waiting",
    });
  });

  it("saves the default range too", () => {
    expect(savedFilters(DEFAULT_FILTERS)).toEqual({ range: "7d" });
  });
});
