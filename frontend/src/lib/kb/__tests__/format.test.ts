import { describe, expect, it } from "vitest";
import { ENTRY_TYPES } from "@/lib/kb/api";
import { badgesOf, dateLabel, groupLabel, TYPE_LABELS } from "@/lib/kb/format";

describe("TYPE_LABELS", () => {
  it("name the four types", () => {
    expect(ENTRY_TYPES.map((t) => TYPE_LABELS[t])).toEqual([
      "Server profile",
      "Resolution",
      "Runbook",
      "Interaction summary",
    ]);
  });
});

/** What the badges are made from: a verified entry with nothing else to say, with `over` on top. */
function entry(over: Partial<Parameters<typeof badgesOf>[0]> = {}): Parameters<typeof badgesOf>[0] {
  return {
    type: "resolution",
    state: "verified",
    stale: false,
    facts_out_of_date: false,
    worked_count: 0,
    ...over,
  };
}

describe("badgesOf", () => {
  it("marks an unreviewed entry as AI-written and unreviewed", () => {
    expect(badgesOf(entry({ state: "unreviewed" }))).toEqual(["AI-WRITTEN", "UNREVIEWED"]);
  });

  it("marks what the platform wrote as made by the platform alone", () => {
    expect(badgesOf(entry({ type: "interaction_summary", state: "platform" }))).toEqual(["MADE BY THE PLATFORM"]);
    expect(badgesOf(entry({ type: "server_profile", state: "platform" }))).toEqual(["MADE BY THE PLATFORM"]);
  });

  it("marks a stale entry as verified and stale", () => {
    expect(badgesOf(entry({ type: "runbook", stale: true }))).toEqual(["VERIFIED", "STALE"]);
  });

  it("marks any other entry as verified", () => {
    expect(badgesOf(entry({ type: "server_profile" }))).toEqual(["VERIFIED"]);
  });

  it("marks a profile whose facts are out of date, whoever wrote its notes", () => {
    const old = { type: "server_profile", facts_out_of_date: true } as const;
    expect(badgesOf(entry({ ...old, state: "platform" }))).toEqual(["MADE BY THE PLATFORM", "FACTS OUT OF DATE"]);
    expect(badgesOf(entry({ ...old, stale: true }))).toEqual(["VERIFIED", "STALE", "FACTS OUT OF DATE"]);
  });

  it("says how often a resolution worked, after its state", () => {
    expect(badgesOf(entry({ worked_count: 2 }))).toEqual(["VERIFIED", "WORKED 2×"]);
    expect(badgesOf(entry({ state: "unreviewed", worked_count: 1 }))).toEqual([
      "AI-WRITTEN",
      "UNREVIEWED",
      "WORKED 1×",
    ]);
  });
});

describe("groupLabel", () => {
  it("names the entry's group", () => {
    expect(groupLabel({ type: "resolution", group_name: "staging" })).toBe("staging");
  });

  it("gives a dash for an interaction summary, which belongs to a session", () => {
    expect(groupLabel({ type: "interaction_summary", group_name: null })).toBe("—");
  });

  it("says Platform for any other entry without a group", () => {
    expect(groupLabel({ type: "runbook", group_name: null })).toBe("Platform");
  });
});

describe("dateLabel", () => {
  it("gives the day of an instant", () => {
    expect(dateLabel("2026-01-05T12:00:00Z")).toBe("5 Jan 2026");
  });
});
