import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { installIntersectionObserver } from "@/__tests__/helpers/intersection-observer";
import { ApprovalsView } from "@/components/audit/approvals-view";
import type { AuditEvent, AuditOptions, SavedView, Story, StoryPage, StorySummary } from "@/lib/audit/api";
import type { Reader } from "@/lib/audit/links";

const api = vi.hoisted(() => ({
  listStories: vi.fn<(q: URLSearchParams, before?: string) => Promise<StoryPage>>(),
  readStory: vi.fn<(id: string) => Promise<Story>>(),
  readEvent: vi.fn<(seq: number) => Promise<AuditEvent>>(),
  readOptions: vi.fn<() => Promise<AuditOptions>>(),
  listSavedViews: vi.fn<() => Promise<SavedView[]>>(),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));

const OPTIONS: AuditOptions = {
  people: [],
  profiles: [],
  models: [],
  systems: [],
  categories: [],
  actions: [],
  servers: [{ id: "srv-web", name: "web-01", group_id: "g-1" }],
  groups: [],
  tags: [],
};

function summary(id: string, extra: Partial<StorySummary> = {}): StorySummary {
  return {
    id,
    requested_at: "2026-12-01T09:00:00Z",
    profile: "Disk helper",
    model: "claude-sonnet-5-5",
    person: { id: "u-ada", name: "Ada Admin" },
    servers: ["web-01"],
    first: `du -sh /var/log # ${id}`,
    steps: 2,
    risk_class: "change",
    outcome: "ran",
    decided_by: ["Bob Boss"],
    seconds_to_decision: 130,
    ...extra,
  };
}

function event(seq: number, action: string, extra: Partial<AuditEvent> = {}): AuditEvent {
  return {
    seq,
    time: `2026-12-01T09:0${seq % 10}:00Z`,
    actor: { type: "human", id: "u-bob", name: "Bob Boss", details: {} },
    on_behalf_of: null,
    action,
    category: "approvals",
    target: { type: "proposal", id: "tc-1", name: null },
    context: { tool_call_id: "tc-1" },
    source: { ip: null, user_agent: null, auth_method: null, mfa: null },
    reason: null,
    change: null,
    result: "success",
    result_detail: null,
    risk_class: null,
    hash: "aa",
    prev_hash: "bb",
    ...extra,
  };
}

const AGENT = { type: "agent", id: null, name: "Disk helper", details: {} };

const STORY: Story = {
  ...summary("tc-1"),
  reason: "The disk is almost full",
  expected_effect: "Frees 2 GB",
  undo: "Nothing to undo",
  events: [
    event(1, "approval.requested", { actor: AGENT }),
    event(2, "approval.viewed", { actor: { type: "human", id: "u-cy", name: "Cy Viewer", details: {} } }),
    event(3, "approval.edited", { change: { before: { command: "rm -rf /var/log" }, after: { command: "du -sh" } } }),
    event(4, "approval.granted", { reason: "Looks safe" }),
    event(5, "tool_call.run", {
      actor: AGENT,
      result_detail: {
        executions: [
          { step: 1, server_id: "srv-web", execution_id: "ex-1", exit_status: 0, error: null },
          { step: 2, server_id: "srv-gone-1234567", execution_id: "ex-2", exit_status: 3, error: null },
        ],
        failed_at: null,
      },
    }),
  ],
  next: event(9, "agent.message_sent", { actor: AGENT, time: "2026-12-01T09:12:00Z" }),
};

const SAVED: SavedView = {
  id: "v1",
  name: "Ran approvals",
  shared: false,
  owner_name: "Ada",
  is_mine: true,
  can_edit: true,
  view: "approvals",
  filters: { range: "7d", outcome: "ran" },
  updated_at: "2026-12-01T10:00:00Z",
};

const READER: Reader = { role: "auditor", userId: "u-aud" };
let replace: ReturnType<typeof vi.fn>;

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

beforeEach(() => {
  replace = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  api.listStories.mockReset().mockResolvedValue({ items: [summary("tc-1"), summary("tc-2")], next_before: null });
  api.readStory.mockReset().mockResolvedValue(STORY);
  api.readEvent.mockReset().mockImplementation((seq) => Promise.resolve(event(seq, "approval.granted")));
  api.readOptions.mockReset().mockResolvedValue(OPTIONS);
  api.listSavedViews.mockReset().mockResolvedValue([SAVED]);
  query("view=approvals");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("ApprovalsView", () => {
  it("shows one row per proposal of the first page of 50", async () => {
    render(<ApprovalsView reader={READER} />);

    const row = (await screen.findByText("du -sh /var/log # tc-1")).closest("tr") as HTMLElement;
    expect(within(row).getByText("du -sh /var/log # tc-1")).toHaveClass("font-mono", "truncate");
    expect(within(row).getByText("Disk helper")).toBeInTheDocument();
    expect(within(row).getByText("claude-sonnet-5-5")).toBeInTheDocument();
    expect(within(row).getByText("Ada Admin")).toBeInTheDocument();
    expect(within(row).getByText("web-01")).toBeInTheDocument();
    expect(within(row).getByText("Change")).toBeInTheDocument();
    expect(within(row).getByText("Ran")).toHaveClass("text-green-ink");
    expect(within(row).getByText("Bob Boss")).toBeInTheDocument();
    expect(within(row).getByText("2 min 10 s")).toBeInTheDocument();
    expect(screen.getByText("du -sh /var/log # tc-2")).toBeInTheDocument();
    const [q, before] = api.listStories.mock.calls[0];
    expect(q.get("limit")).toBe("50");
    expect(q.get("range")).toBe("7d");
    expect(before).toBeUndefined();
  });

  it("colours each outcome and says when a proposal is still waiting", async () => {
    api.listStories.mockResolvedValue({
      items: [
        summary("tc-f", { outcome: "failed" }),
        summary("tc-r", { outcome: "rejected" }),
        summary("tc-e", { outcome: "expired", decided_by: [], seconds_to_decision: null }),
        summary("tc-w", { outcome: "waiting", decided_by: [], seconds_to_decision: null }),
      ],
      next_before: null,
    });
    render(<ApprovalsView reader={READER} />);

    expect(await screen.findByText("Failed")).toHaveClass("text-pink-ink");
    expect(screen.getByText("Rejected")).toHaveClass("text-pink-ink");
    expect(screen.getByText("Expired")).toHaveClass("text-muted-foreground");
    expect(screen.getByText("Waiting")).toHaveClass("text-amber-ink");
  });

  it("puts a chosen outcome in the address, and an outcome of the address in the API query", async () => {
    const user = userEvent.setup();
    render(<ApprovalsView reader={READER} />);
    await screen.findByText("du -sh /var/log # tc-1");

    await user.click(screen.getByRole("combobox", { name: "Outcome" }));
    await user.click(await screen.findByRole("option", { name: "Rejected" }));
    expect(replace).toHaveBeenCalledWith("/audit?view=approvals&outcome=rejected", { scroll: false });

    query("view=approvals&outcome=rejected");
    render(<ApprovalsView reader={READER} />);
    await waitFor(() => expect(api.listStories).toHaveBeenCalledTimes(2));
    expect(api.listStories.mock.calls[1][0].get("outcome")).toBe("rejected");
  });

  it("keeps the open saved view when the outcome changes, and shows that it changed", async () => {
    const user = userEvent.setup();
    query("view=approvals&saved=v1&outcome=ran");
    const { rerender } = render(<ApprovalsView reader={READER} />);
    expect(await screen.findByText("Ran approvals")).toBeInTheDocument();
    expect(screen.queryByText("Changed")).not.toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "Outcome" }));
    await user.click(await screen.findByRole("option", { name: "Rejected" }));
    expect(replace).toHaveBeenCalledWith("/audit?view=approvals&saved=v1&outcome=rejected", { scroll: false });
    query("view=approvals&saved=v1&outcome=rejected");
    rerender(<ApprovalsView reader={READER} />);
    expect(await screen.findByText("Changed")).toBeInTheDocument();
  });

  it("opens a row into its proposal through the address", async () => {
    const user = userEvent.setup();
    query("view=approvals&risk=change");
    render(<ApprovalsView reader={READER} />);
    await user.click(await screen.findByText("du -sh /var/log # tc-1"));
    expect(replace).toHaveBeenCalledWith("/audit?view=approvals&risk=change&proposal=tc-1", { scroll: false });
  });

  it("reads the open proposal's story and tells its steps in order", async () => {
    query("view=approvals&proposal=tc-1");
    render(<ApprovalsView reader={READER} />);

    const story = await screen.findByRole("list", { name: "Story" });
    expect(api.readStory).toHaveBeenCalledWith("tc-1");
    const steps = within(story).getAllByRole("listitem").filter((item) => item.hasAttribute("data-step"));
    expect(steps.map((step) => step.getAttribute("data-step"))).toEqual([
      "proposed",
      "seen",
      "edited",
      "approved",
      "executed",
      "next",
    ]);
    expect(within(steps[0]).getByText("The disk is almost full")).toBeInTheDocument();
    expect(within(steps[0]).getByText("Frees 2 GB")).toBeInTheDocument();
    expect(within(steps[0]).getByText("Nothing to undo")).toBeInTheDocument();
    expect(within(steps[1]).getByText("Cy Viewer")).toBeInTheDocument();
    expect(within(steps[2]).getByLabelText("Before")).toHaveTextContent("rm -rf /var/log");
    expect(within(steps[2]).getByLabelText("After")).toHaveTextContent("du -sh");
    expect(within(steps[3]).getByText("Bob Boss")).toBeInTheDocument();
    expect(within(steps[3]).getByText("Looks safe")).toBeInTheDocument();
    expect(within(steps[4]).getByText("web-01: exit 0")).toBeInTheDocument();
    expect(within(steps[4]).getByText("srv-gone: exit 3")).toBeInTheDocument();
    expect(within(steps[5]).getByText("agent.message_sent")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open in Approvals" })).toHaveAttribute(
      "href",
      "/approvals?proposal=tc-1",
    );
  });

  it("tells a rejection and an expiry", async () => {
    api.readStory.mockResolvedValue({
      ...STORY,
      events: [
        event(1, "approval.requested", { actor: AGENT }),
        event(2, "approval.rejected", { reason: "Too risky" }),
        event(3, "approval.expired", { actor: { type: "system", id: null, name: "approvals", details: {} } }),
      ],
      next: null,
    });
    query("view=approvals&proposal=tc-1");
    render(<ApprovalsView reader={READER} />);

    const story = await screen.findByRole("list", { name: "Story" });
    const steps = within(story).getAllByRole("listitem").filter((item) => item.hasAttribute("data-step"));
    expect(steps.map((step) => step.getAttribute("data-step"))).toEqual(["proposed", "rejected", "expired"]);
    expect(within(steps[1]).getByText("Too risky")).toBeInTheDocument();
  });

  it("opens a step's event in the panel", async () => {
    const user = userEvent.setup();
    query("view=approvals&proposal=tc-1");
    render(<ApprovalsView reader={READER} />);

    const story = await screen.findByRole("list", { name: "Story" });
    await user.click(within(story).getByRole("button", { name: "Open the Approved event" }));
    expect(replace).toHaveBeenCalledWith("/audit?view=approvals&proposal=tc-1&event=4", { scroll: false });

    query("view=approvals&proposal=tc-1&event=4");
    render(<ApprovalsView reader={READER} />);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(api.readEvent).toHaveBeenCalledWith(4);
  });

  it("closes an open row", async () => {
    const user = userEvent.setup();
    query("view=approvals&proposal=tc-1");
    render(<ApprovalsView reader={READER} />);
    await screen.findByRole("list", { name: "Story" });
    await user.click(screen.getByText("du -sh /var/log # tc-1"));
    expect(replace).toHaveBeenCalledWith("/audit?view=approvals", { scroll: false });
  });

  it("loads the next page when the list's end comes on screen", async () => {
    const io = installIntersectionObserver();
    api.listStories
      .mockResolvedValueOnce({ items: [summary("tc-1")], next_before: "cursor-1" })
      .mockResolvedValueOnce({ items: [summary("tc-2")], next_before: null });
    render(<ApprovalsView reader={READER} />);
    await screen.findByText("du -sh /var/log # tc-1");

    act(() => io.show(["end"]));

    expect(await screen.findByText("du -sh /var/log # tc-2")).toBeInTheDocument();
    expect(screen.getByText("du -sh /var/log # tc-1")).toBeInTheDocument();
    expect(api.listStories.mock.calls[1][1]).toBe("cursor-1");
  });

  it("keeps today's search while a proposal and its event open", async () => {
    query("view=approvals&range=today");
    const { rerender } = render(<ApprovalsView reader={READER} />);
    await screen.findByText("du -sh /var/log # tc-1");

    vi.setSystemTime(Date.now() + 60_000);
    query("view=approvals&range=today&proposal=tc-1");
    rerender(<ApprovalsView reader={READER} />);
    await screen.findByRole("list", { name: "Story" });
    query("view=approvals&range=today&proposal=tc-1&event=4");
    rerender(<ApprovalsView reader={READER} />);
    await screen.findByRole("dialog");

    expect(api.listStories).toHaveBeenCalledTimes(1);
  });

  it("reloads the first page on Refresh", async () => {
    const user = userEvent.setup();
    render(<ApprovalsView reader={READER} />);
    await screen.findByText("du -sh /var/log # tc-1");
    api.listStories.mockResolvedValueOnce({ items: [summary("tc-9")], next_before: null });

    await user.click(screen.getByRole("button", { name: "Refresh" }));

    expect(await screen.findByText("du -sh /var/log # tc-9")).toBeInTheDocument();
    expect(api.listStories.mock.calls[1][1]).toBeUndefined();
  });

  it("says when no proposal matches", async () => {
    api.listStories.mockResolvedValue({ items: [], next_before: null });
    render(<ApprovalsView reader={READER} />);
    expect(await screen.findByText("No proposals match these filters")).toBeInTheDocument();
  });
});
