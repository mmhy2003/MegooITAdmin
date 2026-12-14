import { act, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { installIntersectionObserver } from "@/__tests__/helpers/intersection-observer";
import { AgentSessionsList } from "@/components/audit/agent-sessions-list";
import { formatTime } from "@/components/profile/profile-page";
import { ApiError } from "@/lib/api";
import type { AgentSessionPage, AgentSessionRow } from "@/lib/audit/api";

const api = vi.hoisted(() => ({
  listAgentSessions: vi.fn<(before?: string) => Promise<AgentSessionPage>>(),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));

function row(id: string, extra: Partial<AgentSessionRow> = {}): AgentSessionRow {
  return {
    id,
    person: { id: "u-ada", name: "Ada Admin" },
    profile: "Disk helper",
    model: "claude-sonnet-5-5",
    title: "Disk full on db-01",
    started_at: "2026-12-01T09:00:00Z",
    ended_at: "2026-12-01T09:30:00Z",
    input_tokens: 1200,
    output_tokens: 300,
    cost_microusd: 4500,
    ...extra,
  };
}

beforeEach(() => {
  api.listAgentSessions.mockReset();
});

describe("AgentSessionsList", () => {
  it("shows each session as a row that opens it in the assistant", async () => {
    api.listAgentSessions.mockResolvedValue({ items: [row("s-1")], next_before: null });
    render(<AgentSessionsList />);

    const link = await screen.findByRole("link", { name: "Disk full on db-01" });
    expect(link).toHaveAttribute("href", "/assistant?session=s-1");
    const headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers).toEqual(["Person", "Profile", "Model", "Title", "Started", "Ended", "Tokens", "Cost"]);
    const cells = within(screen.getAllByRole("row")[1])
      .getAllByRole("cell")
      .map((c) => c.textContent);
    expect(cells).toEqual([
      "Ada Admin",
      "Disk helper",
      "claude-sonnet-5-5",
      "Disk full on db-01",
      formatTime("2026-12-01T09:00:00Z"),
      formatTime("2026-12-01T09:30:00Z"),
      "1200/300",
      "$0.0045",
    ]);
  });

  it("marks what a session does not have yet", async () => {
    api.listAgentSessions.mockResolvedValue({
      items: [row("s-2", { model: null, title: null, ended_at: null, cost_microusd: null })],
      next_before: null,
    });
    render(<AgentSessionsList />);

    const link = await screen.findByRole("link", { name: "Untitled" });
    expect(link).toHaveAttribute("href", "/assistant?session=s-2");
    const cells = within(screen.getAllByRole("row")[1])
      .getAllByRole("cell")
      .map((c) => c.textContent);
    expect(cells[2]).toBe("-");
    expect(cells[5]).toBe("-");
    expect(cells[7]).toBe("-");
  });

  it("says when there are no sessions", async () => {
    api.listAgentSessions.mockResolvedValue({ items: [], next_before: null });
    render(<AgentSessionsList />);

    expect(await screen.findByText("No agent sessions yet.")).toBeInTheDocument();
  });

  it("reads the next page when the list's end comes on screen", async () => {
    const io = installIntersectionObserver();
    api.listAgentSessions
      .mockResolvedValueOnce({ items: [row("s-1")], next_before: "c1" })
      .mockResolvedValueOnce({ items: [row("s-0", { title: "Older" })], next_before: null });
    render(<AgentSessionsList />);

    await screen.findByRole("link", { name: "Disk full on db-01" });
    expect(api.listAgentSessions).toHaveBeenCalledTimes(1);
    act(() => io.show(["end"]));

    expect(await screen.findByRole("link", { name: "Older" })).toBeInTheDocument();
    expect(api.listAgentSessions).toHaveBeenLastCalledWith("c1");
    expect(screen.queryByText("Loading more…")).not.toBeInTheDocument();
  });

  it("shows a failed read", async () => {
    api.listAgentSessions.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<AgentSessionsList />);

    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
