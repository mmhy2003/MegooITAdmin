import { describe, expect, it } from "vitest";
import { ENTRY_TYPES } from "@/lib/kb/api";
import { badgesOf, dateLabel, TYPE_LABELS } from "@/lib/kb/format";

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

describe("badgesOf", () => {
  it("marks an unreviewed entry as AI-written and unreviewed", () => {
    expect(badgesOf({ type: "resolution", state: "unreviewed", stale: false })).toEqual(["AI-WRITTEN", "UNREVIEWED"]);
  });

  it("marks an unreviewed interaction summary as AI-written alone", () => {
    expect(badgesOf({ type: "interaction_summary", state: "unreviewed", stale: false })).toEqual(["AI-WRITTEN"]);
  });

  it("marks a stale entry as verified and stale", () => {
    expect(badgesOf({ type: "runbook", state: "verified", stale: true })).toEqual(["VERIFIED", "STALE"]);
  });

  it("marks any other entry as verified", () => {
    expect(badgesOf({ type: "server_profile", state: "verified", stale: false })).toEqual(["VERIFIED"]);
    expect(badgesOf({ type: "interaction_summary", state: "verified", stale: false })).toEqual(["VERIFIED"]);
  });
});

describe("dateLabel", () => {
  it("gives the day of an instant", () => {
    expect(dateLabel("2026-01-05T12:00:00Z")).toBe("5 Jan 2026");
  });
});
