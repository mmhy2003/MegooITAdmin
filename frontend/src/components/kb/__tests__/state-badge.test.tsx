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
      entry({ state: "unreviewed", type: "interaction_summary", author_type: "agent" }),
      ["AI-WRITTEN"],
    ],
  ])("draws %s", (_, value, expected) => {
    render(<StateBadge entry={value} />);
    expect(badges()).toEqual(expected);
    expect(screen.getByText(expected[0])).toBeInTheDocument();
  });
});
