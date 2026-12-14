import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProposalPane } from "@/components/approvals/proposal-pane";
import type { Proposal, Reader } from "@/lib/assistant/api";
import { ApiError } from "@/lib/api";

const api = vi.hoisted(() => ({
  readProposal: vi.fn<(id: string) => Promise<Proposal>>(),
  approveProposal: vi.fn<(id: string, code: string | null) => Promise<Proposal>>(),
  editCommand: vi.fn<(id: string, step: number, command: string) => Promise<Proposal>>(),
  rejectProposal: vi.fn<(id: string, reason: string) => Promise<Proposal>>(),
  reportViewed: vi.fn<(id: string) => Promise<void>>(),
}));

vi.mock("@/lib/assistant/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/assistant/api")>()),
  ...api,
}));

const READER: Reader = {
  may_approve: true,
  may_edit: true,
  may_reject: true,
  blocked_by: null,
  approvals_needed: 1,
  approvals_given: 0,
  code_needed: false,
};

function proposal(extra: Partial<Proposal> = {}): Proposal {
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
    steps: [],
    reason: "See how long the server is up.",
    expected_effect: null,
    undo: null,
    agent_session_id: "as1",
    own_session: false,
    expires_at: "2099-12-14T10:15:00Z",
    reader: READER,
    session_person: "Ada",
    ...extra,
  };
}

beforeEach(() => {
  api.readProposal.mockReset().mockResolvedValue(proposal());
  api.approveProposal.mockReset();
  api.editCommand.mockReset();
  api.rejectProposal.mockReset();
  api.reportViewed.mockReset().mockResolvedValue(undefined);
});

afterEach(() => {
  vi.useRealTimers();
});

function state(): HTMLElement {
  return screen.getByTestId("approval-card").querySelector("header")!;
}

describe("ProposalPane", () => {
  it("reads the proposal, draws its card and passes it to onLoaded", async () => {
    const onLoaded = vi.fn();
    render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} onLoaded={onLoaded} />);
    expect(await screen.findByTestId("approval-card")).toHaveTextContent("See how long the server is up.");
    expect(api.readProposal).toHaveBeenCalledExactlyOnceWith("p1");
    expect(onLoaded).toHaveBeenCalledWith(expect.objectContaining({ id: "p1", state: "waiting" }));
  });

  it("reads again when the stamp changes, and reads the new one when the id changes", async () => {
    const { rerender } = render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} />);
    await screen.findByTestId("approval-card");
    api.readProposal.mockResolvedValue(proposal({ state: "rejected" }));
    rerender(<ProposalPane id="p1" stamp="s2" canOpenAnyChat={false} />);
    await waitFor(() => expect(state()).toHaveTextContent("Rejected"));
    expect(api.readProposal).toHaveBeenCalledTimes(2);

    api.readProposal.mockResolvedValue(proposal({ id: "p2", tool: "write_file" }));
    rerender(<ProposalPane id="p2" stamp="s2" canOpenAnyChat={false} />);
    await waitFor(() => expect(screen.getByTestId("approval-card")).toHaveTextContent("write_file"));
    expect(api.readProposal).toHaveBeenLastCalledWith("p2");
  });

  it("reads an approved proposal every 2 s until it has run", async () => {
    vi.useFakeTimers();
    api.readProposal.mockResolvedValue(proposal({ state: "approved" }));
    render(<ProposalPane id="p1" stamp={null} canOpenAnyChat={false} />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(api.readProposal).toHaveBeenCalledTimes(1);

    await act(() => vi.advanceTimersByTimeAsync(1999));
    expect(api.readProposal).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(api.readProposal).toHaveBeenCalledTimes(2);

    api.readProposal.mockResolvedValue(proposal({ state: "run" }));
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(api.readProposal).toHaveBeenCalledTimes(3);
    expect(state()).toHaveTextContent("Run");

    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(api.readProposal).toHaveBeenCalledTimes(3);
  });

  it("approves through the API and shows the answered proposal", async () => {
    api.approveProposal.mockResolvedValue(proposal({ state: "approved" }));
    render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(api.approveProposal).toHaveBeenCalledWith("p1", null);
    await waitFor(() => expect(state()).toHaveTextContent("Approved"));
  });

  it("rejects through the API and shows the answered proposal", async () => {
    api.rejectProposal.mockResolvedValue(proposal({ state: "rejected" }));
    render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} />);
    await userEvent.click(await screen.findByRole("button", { name: "Reject" }));
    await userEvent.type(screen.getByRole("textbox"), "Not now");
    await userEvent.click(screen.getByRole("button", { name: "Reject proposal" }));
    expect(api.rejectProposal).toHaveBeenCalledWith("p1", "Not now");
    await waitFor(() => expect(state()).toHaveTextContent("Rejected"));
  });

  it("shows a refused decision on the card", async () => {
    api.approveProposal.mockRejectedValue(new ApiError(409, "not_waiting"));
    render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
    expect(state()).toHaveTextContent("Waiting");
  });

  it.each([
    ["its own session", { own_session: true }, false],
    ["a person who may open any chat", {}, true],
  ])("links to the chat for %s", async (_, extra, canOpenAnyChat) => {
    api.readProposal.mockResolvedValue(proposal(extra));
    render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={canOpenAnyChat} />);
    expect(await screen.findByRole("link", { name: "Open the chat" })).toHaveAttribute(
      "href",
      "/assistant?session=as1",
    );
  });

  it("does not link to someone else's chat", async () => {
    render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} />);
    await screen.findByTestId("approval-card");
    expect(screen.queryByRole("link", { name: "Open the chat" })).toBeNull();
  });

  it.each([404, 403])("says the proposal cannot be read on a %i", async (status) => {
    api.readProposal.mockRejectedValue(new ApiError(status, "not_found"));
    render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} />);
    expect(await screen.findByText("This proposal does not exist, or you may not read it.")).toBeInTheDocument();
    expect(screen.queryByTestId("approval-card")).toBeNull();
  });

  it("calls onBack from Back to the list, and shows no Back without it", async () => {
    const onBack = vi.fn();
    const { rerender } = render(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} onBack={onBack} />);
    await userEvent.click(screen.getByRole("button", { name: "Back to the list" }));
    expect(onBack).toHaveBeenCalledOnce();
    rerender(<ProposalPane id="p1" stamp="s1" canOpenAnyChat={false} />);
    expect(screen.queryByRole("button", { name: "Back to the list" })).toBeNull();
  });
});
