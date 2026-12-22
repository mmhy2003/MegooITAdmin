import { describe, expect, it } from "vitest";
import { filtersOf, type KbFilters, queryOf, viewOf } from "@/lib/kb/filters";

const GROUP = "6f0c2b1e-0000-4000-8000-000000000001";
const SERVER = "6f0c2b1e-0000-4000-8000-000000000002";

describe("filtersOf and queryOf", () => {
  it("read an empty address as no filters and write no filters as an empty address", () => {
    expect(filtersOf(new URLSearchParams())).toEqual({});
    expect(queryOf("entries", {})).toBe("");
  });

  it("round-trip every filter", () => {
    const f: KbFilters = {
      q: "nginx bind",
      type: "runbook",
      state: "stale",
      group: GROUP,
      server: SERVER,
      tag: "web",
    };
    const query = queryOf("entries", f);
    expect(query).toBe(`q=nginx+bind&type=runbook&state=stale&group=${GROUP}&server=${SERVER}&tag=web`);
    expect(filtersOf(new URLSearchParams(query))).toEqual(f);
  });

  it("write the view first when it is not entries, and round-trip with it", () => {
    const query = queryOf("review", { tag: "web" });
    expect(query).toBe("view=review&tag=web");
    expect(filtersOf(new URLSearchParams(query))).toEqual({ tag: "web" });
    expect(queryOf("review", {})).toBe("view=review");
  });

  it("drop blank values and a type or state they do not know", () => {
    const params = new URLSearchParams("q=&type=article&state=pending&group=&tag=db");
    expect(filtersOf(params)).toEqual({ tag: "db" });
    expect(queryOf("entries", { q: "", tag: "db" })).toBe("tag=db");
  });

  it("read every state and type", () => {
    for (const state of ["verified", "unreviewed", "stale"] as const) {
      expect(filtersOf(new URLSearchParams({ state }))).toEqual({ state });
    }
    for (const type of ["server_profile", "resolution", "runbook", "interaction_summary"] as const) {
      expect(filtersOf(new URLSearchParams({ type }))).toEqual({ type });
    }
  });
});

describe("viewOf", () => {
  it("is review only for a person who may review", () => {
    expect(viewOf("review", true)).toBe("review");
    expect(viewOf("review", false)).toBe("entries");
  });

  it("is entries for anything else", () => {
    expect(viewOf(null, true)).toBe("entries");
    expect(viewOf("entries", true)).toBe("entries");
    expect(viewOf("history", true)).toBe("entries");
  });
});
