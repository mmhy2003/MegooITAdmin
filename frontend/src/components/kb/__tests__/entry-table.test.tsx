import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { EntryTable } from "@/components/kb/entry-table";
import type { KbHit } from "@/lib/kb/api";
import { dateLabel } from "@/lib/kb/format";

function entry(over: Partial<KbHit>): KbHit {
  return {
    id: "e1",
    group_id: "g-staging",
    group_name: "staging",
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
    excerpt: null,
    ...over,
  };
}

const AGENT = entry({
  id: "e-agent",
  title: "Nginx restarts after a reload",
  type: "runbook",
  servers: [
    { id: "s-web", name: "web-01" },
    { id: null, name: "web-02" },
  ],
  tags: ["nginx", "web"],
  state: "unreviewed",
  author_type: "agent",
  author_name: "Claude Code",
  updated_at: "2026-12-20T09:00:00Z",
});
const STALE = entry({
  id: "e-stale",
  title: "Postgres profile",
  type: "server_profile",
  group_id: null,
  group_name: null,
  state: "verified",
  stale: true,
  last_verified: { at: "2026-03-01T10:00:00Z", by_name: "Mona", version: 2 },
  updated_at: "2026-03-01T10:00:00Z",
});

function cells(title: string): string[] {
  const row = screen.getByRole("row", { name: new RegExp(title) });
  return within(row)
    .getAllByRole("cell")
    .map((c) => c.textContent ?? "");
}

describe("EntryTable", () => {
  it("has the mockup's columns", () => {
    render(<EntryTable entries={[AGENT]} searched={false} hasMore={false} onMore={() => {}} />);
    expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "Title",
      "Type",
      "Group",
      "Servers",
      "Tags",
      "State",
      "Last verified",
      "Updated",
    ]);
  });

  it("shows an agent's unreviewed entry with its servers, tags and badges", () => {
    render(<EntryTable entries={[AGENT, STALE]} searched={false} hasMore={false} onMore={() => {}} />);
    expect(screen.getByRole("link", { name: AGENT.title })).toHaveAttribute("href", "/knowledge-base/e-agent");
    expect(cells(AGENT.title)).toEqual([
      AGENT.title,
      "Runbook",
      "staging",
      "web-01, web-02",
      "nginxweb",
      "AI-WRITTENUNREVIEWED",
      "—",
      dateLabel(AGENT.updated_at),
    ]);
  });

  it("shows a stale platform entry with its last verification", () => {
    render(<EntryTable entries={[AGENT, STALE]} searched={false} hasMore={false} onMore={() => {}} />);
    expect(cells(STALE.title)).toEqual([
      STALE.title,
      "Server profile",
      "Platform",
      "—",
      "",
      "VERIFIEDSTALE",
      dateLabel("2026-03-01T10:00:00Z"),
      dateLabel(STALE.updated_at),
    ]);
  });

  it("shows a dash as an interaction summary's group", () => {
    const summary = entry({
      id: "e-summary",
      title: "Free the disk",
      type: "interaction_summary",
      group_id: null,
      group_name: null,
      state: "platform",
      author_type: "platform",
      author_name: "MegooITAdmin",
    });
    render(<EntryTable entries={[summary]} searched={false} hasMore={false} onMore={() => {}} />);
    expect(cells(summary.title).slice(1, 3)).toEqual(["Interaction summary", "—"]);
    expect(cells(summary.title)[5]).toBe("MADE BY THE PLATFORM");
  });

  it("shows a search's order and each excerpt under its title", () => {
    const found = { ...AGENT, excerpt: [{ text: "reload ", match: false }, { text: "nginx", match: true }] };
    render(<EntryTable entries={[found, STALE]} searched hasMore={false} onMore={() => {}} />);
    expect(screen.getByText("Best match first")).toBeInTheDocument();
    expect(cells(AGENT.title)[0]).toBe(`${AGENT.title}reload nginx`);
    expect(screen.getByText("nginx", { selector: "mark" })).toBeInTheDocument();
    expect(cells(STALE.title)[0]).toBe(STALE.title);
  });

  it("shows neither without a search", () => {
    const found = { ...AGENT, excerpt: [{ text: "reload ", match: false }, { text: "nginx", match: true }] };
    render(<EntryTable entries={[found]} searched={false} hasMore={false} onMore={() => {}} />);
    expect(screen.queryByText("Best match first")).not.toBeInTheDocument();
    expect(cells(AGENT.title)[0]).toBe(AGENT.title);
  });

  it("offers Load more only when there is more", async () => {
    const onMore = vi.fn();
    const { rerender } = render(<EntryTable entries={[AGENT]} searched={false} hasMore={false} onMore={onMore} />);
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();

    rerender(<EntryTable entries={[AGENT]} searched={false} hasMore onMore={onMore} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Load more" }));
    expect(onMore).toHaveBeenCalledOnce();
  });

  it("says when nothing matches", () => {
    render(<EntryTable entries={[]} searched={false} hasMore={false} onMore={() => {}} />);
    expect(screen.getByText("No entries match these filters.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
