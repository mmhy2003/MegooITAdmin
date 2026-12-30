import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StateBadge } from "@/components/kb/state-badge";
import type { KbEntry } from "@/lib/kb/api";

function entry(over: Partial<KbEntry>): KbEntry {
  return {
    id: "e1",
    group_id: null,
    group_name: null,
    type: "resolution",
    title: "Disk full",
    tags: [],
    servers: [],
    state: "verified",
    stale: false,
    facts_out_of_date: false,
    worked_count: 0,
    last_verified: null,
    current_version: 1,
    author_type: "human",
    author_name: "Ada",
    redacted: 0,
    masked: 0,
    created_at: "2026-01-05T00:00:00Z",
    updated_at: "2026-01-05T00:00:00Z",
    can_manage: false,
    ...over,
  };
}

function badges(): string[] {
  return [...document.querySelectorAll('[data-slot="badge"]')].map((badge) => badge.textContent ?? "");
}

describe("StateBadge", () => {
  it.each([
    ["a verified entry", entry({}), ["VERIFIED"]],
    ["a stale entry", entry({ stale: true }), ["VERIFIED", "STALE"]],
    ["an unreviewed entry", entry({ state: "unreviewed", author_type: "agent" }), ["AI-WRITTEN", "UNREVIEWED"]],
    [
      "an interaction summary",
      entry({ state: "platform", type: "interaction_summary", author_type: "platform" }),
      ["MADE BY THE PLATFORM"],
    ],
    [
      "a profile whose facts are out of date",
      entry({ type: "server_profile", facts_out_of_date: true }),
      ["VERIFIED", "FACTS OUT OF DATE"],
    ],
    ["a resolution that worked", entry({ worked_count: 2 }), ["VERIFIED", "WORKED 2×"]],
  ])("draws %s", (_, value, expected) => {
    render(<StateBadge entry={value} />);
    expect(badges()).toEqual(expected);
    expect(screen.getByText(expected[0])).toBeInTheDocument();
  });

  it("colours the platform's badge as neutral, old facts as a warning and what worked as good", () => {
    render(<StateBadge entry={entry({ state: "platform", facts_out_of_date: true, worked_count: 1 })} />);
    expect(screen.getByText("MADE BY THE PLATFORM")).toHaveClass("border-line", "text-muted-foreground");
    expect(screen.getByText("FACTS OUT OF DATE")).toHaveClass("border-amber", "text-amber-ink");
    expect(screen.getByText("WORKED 1×")).toHaveClass("border-green", "text-green-ink");
  });
});
