import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ProposalList } from "@/components/approvals/proposal-list";
import type { ProposalSummary, Reader } from "@/lib/assistant/api";

const NOW = new Date("2026-12-14T10:00:00Z");

const READER: Reader = {
  may_approve: false,
  may_edit: false,
  may_reject: false,
  blocked_by: "not_an_approver",
  approvals_needed: 1,
  approvals_given: 0,
  code_needed: false,
};

function row(fields: Partial<ProposalSummary> = {}, reader: Partial<Reader> = {}): ProposalSummary {
  return {
    id: "p1",
    tool: "run_command",
    risk_class: "change",
    server_group_id: "g1",
    server_group_name: "Web",
    servers: ["web-1", "web-2"],
    step_count: 1,
    state: "waiting",
    created_at: "2026-12-14T09:00:00Z",
    approvers: [],
    reader: { ...READER, ...reader },
    expires_at: "2026-12-14T10:15:00Z",
    session_person: "Dana",
    ...fields,
  };
}

const ITEMS = [
  row({ id: "p1", risk_class: "destructive" }, { may_approve: true, blocked_by: null }),
  row({ id: "p2", tool: "write_file", servers: ["db-1"], server_group_name: null, session_person: null }),
];

function draw(extra: Partial<Parameters<typeof ProposalList>[0]> = {}) {
  const onSelect = vi.fn();
  render(
    <ProposalList items={ITEMS} selectedId={null} now={NOW} onSelect={onSelect} emptyText="Nothing here." {...extra} />,
  );
  return onSelect;
}

function rows(): HTMLElement[] {
  return within(screen.getByRole("list", { name: "Proposals" })).getAllByRole("button");
}

describe("ProposalList", () => {
  it("draws a row per proposal in the given order, with its risk, title, meta, time and status", () => {
    draw();
    const [first, second] = rows();
    expect(rows()).toHaveLength(2);
    expect(first).toHaveTextContent("Destructive");
    expect(first).toHaveTextContent("run_command on web-1, web-2");
    expect(first).toHaveTextContent("Web · for Dana");
    expect(within(first).getByText("Needs you")).toHaveAttribute("data-slot", "badge");
    expect(within(first).getByText("Needs you")).toHaveClass("text-amber-ink");
    expect(first.querySelector("time")).toHaveAttribute("dateTime", "2026-12-14T09:00:00Z");
    expect(second).toHaveTextContent("Change");
    expect(second).toHaveTextContent("write_file on db-1");
    expect(second).toHaveTextContent("No group · for a removed account");
    expect(second).toHaveTextContent("Waiting for an approver");
    expect(within(second).getByText("Waiting for an approver")).not.toHaveClass("text-amber-ink");
  });

  it("marks the selected row as current", () => {
    draw({ selectedId: "p2" });
    const [first, second] = rows();
    expect(first).not.toHaveAttribute("aria-current");
    expect(second).toHaveAttribute("aria-current", "true");
  });

  it("calls onSelect with the clicked row's id", async () => {
    const onSelect = draw();
    await userEvent.click(rows()[1]);
    expect(onSelect).toHaveBeenCalledWith("p2");
  });

  it("shows the empty text without items", () => {
    draw({ items: [] });
    expect(screen.getByText("Nothing here.")).toBeInTheDocument();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("shows Load more only when onLoadMore is given", () => {
    draw();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("calls onLoadMore from Load more", async () => {
    const onLoadMore = vi.fn();
    draw({ onLoadMore });
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(onLoadMore).toHaveBeenCalledOnce();
  });
});
