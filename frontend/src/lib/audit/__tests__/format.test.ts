import { describe, expect, it } from "vitest";
import {
  ACTOR_LABELS,
  OUTCOME_LABELS,
  RANGE_LABELS,
  RESULT_LABELS,
  actorTypeOf,
  categoryLabel,
  shortId,
} from "@/lib/audit/format";

describe("labels", () => {
  it("names the actor types as the badges do", () => {
    expect(ACTOR_LABELS).toEqual({ human: "Human", agent: "AI agent", system: "System" });
  });

  it("names the results, the ranges and the outcomes", () => {
    expect(RESULT_LABELS).toEqual({ success: "Success", failure: "Failure", error: "Error" });
    expect(RANGE_LABELS).toEqual({ "1h": "Last hour", today: "Today", "7d": "Last 7 days", custom: "Custom" });
    expect(OUTCOME_LABELS).toEqual({
      ran: "Ran",
      failed: "Failed",
      rejected: "Rejected",
      expired: "Expired",
      waiting: "Waiting",
    });
  });
});

describe("actorTypeOf", () => {
  it("reads the actor's type, and a type it does not know as System", () => {
    expect(actorTypeOf({ actor: { type: "agent" } })).toBe("agent");
    expect(actorTypeOf({ actor: { type: "human" } })).toBe("human");
    expect(actorTypeOf({ actor: { type: "robot" } })).toBe("system");
  });
});

describe("categoryLabel", () => {
  const options = { categories: [{ key: "remote", label: "Remote sessions" }] };

  it("names a category by the options, and by its key otherwise", () => {
    expect(categoryLabel("remote", options)).toBe("Remote sessions");
    expect(categoryLabel("other", options)).toBe("other");
    expect(categoryLabel("remote", null)).toBe("remote");
  });
});

describe("shortId", () => {
  it("keeps the first 8 characters", () => {
    expect(shortId("6f0c2b1e-0000-4000-8000-000000000001")).toBe("6f0c2b1e");
    expect(shortId("abc")).toBe("abc");
  });
});
