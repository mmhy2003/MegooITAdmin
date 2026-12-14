import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mockMatchMedia } from "@/__tests__/helpers/match-media";
import { useInboxStamp } from "@/components/approvals/approvals-provider";
import { ApprovalsPage } from "@/components/approvals/approvals-page";
import type { Proposal, ProposalFilters, ProposalPage, ProposalSummary, Reader } from "@/lib/assistant/api";

const api = vi.hoisted(() => ({
  listProposals: vi.fn<(filters: ProposalFilters) => Promise<ProposalPage>>(),
  readProposal: vi.fn<(id: string) => Promise<Proposal>>(),
  reportViewed: vi.fn<(id: string) => Promise<void>>(),
}));

vi.mock("@/lib/assistant/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/assistant/api")>()),
  ...api,
}));

vi.mock("@/components/approvals/approvals-provider", () => ({ useInboxStamp: vi.fn(() => "s1") }));

const READER: Reader = {
  may_approve: true,
  may_edit: true,
  may_reject: true,
  blocked_by: null,
  approvals_needed: 1,
  approvals_given: 0,
  code_needed: false,
};

function summary(extra: Partial<ProposalSummary> = {}): ProposalSummary {
  return {
    id: "p1",
    tool: "run_command",
    risk_class: "change",
    server_group_id: "g1",
    server_group_name: "Web",
    servers: ["web-1"],
    step_count: 1,
    state: "waiting",
    created_at: "2026-12-14T10:00:00Z",
    approvers: [],
    expires_at: "2099-12-14T10:15:00Z",
    reader: READER,
    session_person: "Ada",
    ...extra,
  };
}

function proposal(extra: Partial<Proposal> = {}): Proposal {
  return {
    ...summary(),
    steps: [],
    reason: "See how long the server is up.",
    expected_effect: null,
    undo: null,
    agent_session_id: "as1",
    own_session: false,
    ...extra,
  };
}

const ME = {
  user: { id: "u1", name: "Ada", email: "ada@example.com", platform_role: "operator" },
  password_changed_at: "2026-01-01T00:00:00Z",
  totp_confirmed_at: null,
  recovery_codes_left: 0,
  grants: [],
};

const GROUPS = [{ id: "g1", name: "Web" }];

const fetchMock = vi.fn();
let replace: ReturnType<typeof vi.fn>;

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

function page(items: ProposalSummary[], next_before: string | null = null): ProposalPage {
  return { items, next_before };
}

function list(): HTMLElement {
  return screen.getByRole("list", { name: "Proposals" });
}

beforeEach(() => {
  fetchMock.mockImplementation((url: string) => {
    const body = url === "/api/auth/me" ? ME : url === "/api/server-groups" ? GROUPS : null;
    const headers = { "content-type": "application/json" };
    if (body === null) return Promise.resolve(new Response(JSON.stringify({ detail: "x" }), { status: 404 }));
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers }));
  });
  vi.stubGlobal("fetch", fetchMock);
  replace = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  vi.mocked(useInboxStamp).mockReturnValue("s1");
  api.listProposals.mockReset().mockResolvedValue(page([summary()]));
  api.readProposal.mockReset().mockResolvedValue(proposal());
  api.reportViewed.mockReset().mockResolvedValue(undefined);
  query("");
});

afterEach(() => {
  fetchMock.mockReset();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("ApprovalsPage", () => {
  it("lists the waiting proposals by default", async () => {
    render(<ApprovalsPage />);
    expect(await within(list()).findByRole("button", { name: /run_command on web-1/ })).toBeInTheDocument();
    expect(api.listProposals).toHaveBeenCalledExactlyOnceWith({ waiting: true, limit: 100 });
    expect(screen.getByRole("tab", { name: "Waiting" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("combobox", { name: "State" })).not.toBeInTheDocument();
  });

  it("asks for the decided proposals under History, and the tabs change the address", async () => {
    const user = userEvent.setup();
    query("tab=history");
    render(<ApprovalsPage />);
    await waitFor(() => expect(api.listProposals).toHaveBeenCalledWith({ waiting: false, limit: 100 }));
    expect(screen.getByRole("tab", { name: "History" })).toHaveAttribute("aria-selected", "true");
    await user.click(screen.getByRole("tab", { name: "Waiting" }));
    expect(replace).toHaveBeenCalledWith("/approvals");
  });

  it("the group filter changes the address and the request", async () => {
    const user = userEvent.setup();
    render(<ApprovalsPage />);
    await user.click(screen.getByRole("combobox", { name: "Group" }));
    await user.click(await screen.findByRole("option", { name: "Web" }));
    expect(replace).toHaveBeenCalledWith("/approvals?group=g1");

    query("group=g1");
    render(<ApprovalsPage />);
    await waitFor(() =>
      expect(api.listProposals).toHaveBeenCalledWith({ waiting: true, server_group_id: "g1", limit: 100 }),
    );
  });

  it("the state filter, under History only, changes the address and the request", async () => {
    const user = userEvent.setup();
    query("tab=history");
    render(<ApprovalsPage />);
    await user.click(screen.getByRole("combobox", { name: "State" }));
    await user.click(await screen.findByRole("option", { name: "Rejected" }));
    expect(replace).toHaveBeenCalledWith("/approvals?tab=history&state=rejected");

    api.listProposals.mockClear();
    query("tab=history&state=rejected");
    render(<ApprovalsPage />);
    await waitFor(() =>
      expect(api.listProposals).toHaveBeenCalledWith({ waiting: false, state: "rejected", limit: 100 }),
    );
  });

  it("ignores a state under Waiting", async () => {
    query("state=rejected");
    render(<ApprovalsPage />);
    await waitFor(() => expect(api.listProposals).toHaveBeenCalledExactlyOnceWith({ waiting: true, limit: 100 }));
  });

  it("reads the list again when the stamp changes", async () => {
    const { rerender } = render(<ApprovalsPage />);
    await waitFor(() => expect(api.listProposals).toHaveBeenCalledTimes(1));
    vi.mocked(useInboxStamp).mockReturnValue("s2");
    rerender(<ApprovalsPage />);
    await waitFor(() => expect(api.listProposals).toHaveBeenCalledTimes(2));
  });

  it("keeps the list on screen while the stamp's read is on its way", async () => {
    const { rerender } = render(<ApprovalsPage />);
    expect(await within(list()).findByRole("button", { name: /run_command on web-1/ })).toBeInTheDocument();
    api.listProposals.mockReturnValue(new Promise(() => {}));
    vi.mocked(useInboxStamp).mockReturnValue("s2");
    rerender(<ApprovalsPage />);
    await waitFor(() => expect(api.listProposals).toHaveBeenCalledTimes(2));
    expect(within(list()).getByRole("button", { name: /run_command on web-1/ })).toBeInTheDocument();
  });

  it("keeps the older pages it loaded when the stamp reads the list again", async () => {
    const user = userEvent.setup();
    query("tab=history");
    api.listProposals.mockResolvedValueOnce(page([summary({ state: "run" })], "t1"));
    api.listProposals.mockResolvedValueOnce(
      page([summary({ id: "p2", state: "run", servers: ["db-1"], created_at: "2026-12-13T10:00:00Z" })]),
    );
    const { rerender } = render(<ApprovalsPage />);
    await user.click(await screen.findByRole("button", { name: "Load more" }));
    await within(list()).findByRole("button", { name: /run_command on db-1/ });

    api.listProposals.mockResolvedValueOnce(
      page(
        [
          summary({ id: "p3", state: "run", servers: ["mail-1"], created_at: "2026-12-14T11:00:00Z" }),
          summary({ state: "run" }),
        ],
        "t1",
      ),
    );
    vi.mocked(useInboxStamp).mockReturnValue("s2");
    rerender(<ApprovalsPage />);
    expect(await within(list()).findByRole("button", { name: /run_command on mail-1/ })).toBeInTheDocument();
    const rows = within(list()).getAllByRole("button");
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining("mail-1"),
      expect.stringContaining("web-1"),
      expect.stringContaining("db-1"),
    ]);
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  it("loads more with next_before", async () => {
    const user = userEvent.setup();
    api.listProposals.mockResolvedValueOnce(page([summary()], "t1"));
    api.listProposals.mockResolvedValueOnce(page([summary({ id: "p2", servers: ["db-1"] })]));
    render(<ApprovalsPage />);
    await user.click(await screen.findByRole("button", { name: "Load more" }));
    expect(api.listProposals).toHaveBeenLastCalledWith({ waiting: true, limit: 100, before: "t1" });
    expect(await within(list()).findByRole("button", { name: /run_command on db-1/ })).toBeInTheDocument();
    expect(within(list()).getByRole("button", { name: /run_command on web-1/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  it("drops a waiting row once its time has passed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date("2026-12-14T10:10:00Z") });
    api.listProposals.mockResolvedValue(page([summary({ expires_at: "2026-12-14T10:10:02Z" })]));
    render(<ApprovalsPage />);
    expect(await within(list()).findByRole("button", { name: /run_command on web-1/ })).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(within(list()).queryByRole("button", { name: /run_command on web-1/ })).not.toBeInTheDocument();
    expect(screen.getByText("Nothing waits for a decision.")).toBeInTheDocument();
  });

  it("selects nothing on open", async () => {
    render(<ApprovalsPage />);
    const row = await within(list()).findByRole("button", { name: /run_command on web-1/ });
    expect(row).not.toHaveAttribute("aria-current");
    expect(screen.queryByRole("region", { name: "Proposal" })).not.toBeInTheDocument();
    expect(api.readProposal).not.toHaveBeenCalled();
  });

  it("a click on a row puts it in the address", async () => {
    const user = userEvent.setup();
    query("group=g1");
    render(<ApprovalsPage />);
    await user.click(await within(list()).findByRole("button", { name: /run_command on web-1/ }));
    expect(replace).toHaveBeenCalledWith("/approvals?group=g1&proposal=p1");
  });

  it("?proposal opens the pane", async () => {
    query("proposal=p1");
    render(<ApprovalsPage />);
    expect(await screen.findByTestId("approval-card")).toHaveTextContent("See how long the server is up.");
    expect(api.readProposal).toHaveBeenCalledWith("p1");
    expect(within(list()).getByRole("button", { name: /run_command on web-1/ })).toHaveAttribute(
      "aria-current",
      "true",
    );
    expect(replace).not.toHaveBeenCalled();
  });

  it("moves a decided proposal to History, keeping it", async () => {
    api.readProposal.mockResolvedValue(proposal({ state: "rejected" }));
    query("group=g1&proposal=p1");
    render(<ApprovalsPage />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/approvals?group=g1&proposal=p1&tab=history"));
  });

  it("keeps a proposal decided while it is open where it is", async () => {
    query("proposal=p1");
    const { rerender } = render(<ApprovalsPage />);
    await screen.findByTestId("approval-card");
    api.readProposal.mockResolvedValue(proposal({ state: "rejected" }));
    vi.mocked(useInboxStamp).mockReturnValue("s2");
    rerender(<ApprovalsPage />);
    await waitFor(() => expect(api.readProposal).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByTestId("approval-card")).toHaveTextContent("Rejected"));
    expect(replace).not.toHaveBeenCalled();
  });

  it("leaves a decided proposal under History where it is", async () => {
    api.readProposal.mockResolvedValue(proposal({ state: "rejected" }));
    query("tab=history&proposal=p1");
    render(<ApprovalsPage />);
    await screen.findByTestId("approval-card");
    expect(replace).not.toHaveBeenCalled();
  });

  it("offers the chat to the Owner and Auditors", async () => {
    fetchMock.mockImplementation((url: string) => {
      const body = url === "/api/auth/me" ? { ...ME, user: { ...ME.user, platform_role: "auditor" } } : GROUPS;
      const headers = { "content-type": "application/json" };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers }));
    });
    query("proposal=p1");
    render(<ApprovalsPage />);
    expect(await screen.findByRole("link", { name: "Open the chat" })).toHaveAttribute(
      "href",
      "/assistant?session=as1",
    );
  });

  it("does not offer someone else's chat to an Operator", async () => {
    query("proposal=p1");
    render(<ApprovalsPage />);
    await screen.findByTestId("approval-card");
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/auth/me", expect.anything()));
    expect(screen.queryByRole("link", { name: "Open the chat" })).not.toBeInTheDocument();
  });

  describe("on a phone", () => {
    beforeEach(() => {
      mockMatchMedia({ width: 400 });
    });

    it("shows the list alone without a selection", async () => {
      render(<ApprovalsPage />);
      expect(await within(list()).findByRole("button", { name: /run_command on web-1/ })).toBeInTheDocument();
      expect(screen.queryByRole("region", { name: "Proposal" })).not.toBeInTheDocument();
    });

    it("shows the pane alone with a selection, and Back clears it", async () => {
      const user = userEvent.setup();
      query("group=g1&proposal=p1");
      render(<ApprovalsPage />);
      expect(await screen.findByTestId("approval-card")).toBeInTheDocument();
      expect(screen.queryByRole("list", { name: "Proposals" })).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Back to the list" }));
      expect(replace).toHaveBeenCalledWith("/approvals?group=g1");
    });
  });

  describe("empty texts", () => {
    beforeEach(() => {
      api.listProposals.mockResolvedValue(page([]));
    });

    it("under Waiting", async () => {
      render(<ApprovalsPage />);
      expect(await screen.findByText("Nothing waits for a decision.")).toBeInTheDocument();
    });

    it("under History", async () => {
      query("tab=history");
      render(<ApprovalsPage />);
      expect(await screen.findByText("No decided proposals yet.")).toBeInTheDocument();
    });

    it("with a filter", async () => {
      query("tab=history&state=run");
      render(<ApprovalsPage />);
      expect(await screen.findByText("No proposals match these filters.")).toBeInTheDocument();
    });

    it("with a group under Waiting", async () => {
      query("group=g1");
      render(<ApprovalsPage />);
      expect(await screen.findByText("No proposals match these filters.")).toBeInTheDocument();
    });
  });
});
