import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { installIntersectionObserver } from "@/__tests__/helpers/intersection-observer";
import { EventTimeline } from "@/components/audit/event-timeline";
import { ApiError } from "@/lib/api";
import type { AuditEvent, AuditOptions, EventPage, OutputOut, SavedView } from "@/lib/audit/api";
import type { Reader } from "@/lib/audit/links";

const api = vi.hoisted(() => ({
  listEvents: vi.fn<(q: URLSearchParams, before?: string) => Promise<EventPage>>(),
  readEvent: vi.fn<(seq: number) => Promise<AuditEvent>>(),
  readOutput: vi.fn<(seq: number) => Promise<OutputOut>>(),
  readOptions: vi.fn<() => Promise<AuditOptions>>(),
  listSavedViews: vi.fn<() => Promise<SavedView[]>>(),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));

/** The Export menu, keeping the query it was given: nothing in the menu itself asks for it before an export. */
const exportMenu = vi.hoisted(() => ({ query: null as (() => URLSearchParams) | null }));
vi.mock("@/components/audit/export-menu", () => ({
  ExportMenu: ({ query }: { query: () => URLSearchParams }) => {
    exportMenu.query = query;
    return <button type="button">Export</button>;
  },
}));

const OPTIONS: AuditOptions = {
  people: [{ id: "u-ada", name: "Ada Admin" }],
  profiles: [],
  models: [],
  systems: [],
  categories: [],
  actions: [],
  servers: [],
  groups: [],
  tags: [],
};

function event(seq: number, extra: Partial<AuditEvent> = {}): AuditEvent {
  return {
    seq,
    time: "2026-12-01T09:00:00Z",
    actor: { type: "human", id: "u-ada", name: "Ada Admin", details: {} },
    on_behalf_of: null,
    action: `action.number_${seq}`,
    category: "other",
    target: null,
    context: {},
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

const SAVED: SavedView = {
  id: "v1",
  name: "Risky changes",
  shared: false,
  owner_name: "Ada",
  is_mine: true,
  can_edit: true,
  view: "timeline",
  filters: { range: "7d", risk: "change" },
  updated_at: "2026-12-01T10:00:00Z",
};

const READER: Reader = { role: "auditor", userId: "u-aud" };
let replace: ReturnType<typeof vi.fn>;

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

function renderTimeline(props: Partial<Parameters<typeof EventTimeline>[0]> = {}) {
  return render(<EventTimeline basePath="/audit" baseQuery={{ view: "timeline" }} reader={READER} {...props} />);
}

beforeEach(() => {
  replace = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  api.listEvents.mockReset().mockResolvedValue({ items: [event(2), event(1)], next_before: null });
  api.readEvent.mockReset().mockImplementation((seq) => Promise.resolve(event(seq)));
  api.readOutput.mockReset();
  api.readOptions.mockReset().mockResolvedValue(OPTIONS);
  api.listSavedViews.mockReset().mockResolvedValue([SAVED]);
  query("");
  exportMenu.query = null;
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("EventTimeline", () => {
  it("reads the first page of 50 with the filters of the address and the fixed ones", async () => {
    query("view=timeline&risk=destructive");
    renderTimeline({ fixed: { actor_type: "agent" } });
    expect(await screen.findByText("action.number_2")).toBeInTheDocument();
    expect(api.listEvents).toHaveBeenCalledTimes(1);
    const [q, before] = api.listEvents.mock.calls[0];
    expect(q.get("limit")).toBe("50");
    expect(q.get("risk")).toBe("destructive");
    expect(q.get("actor_type")).toBe("agent");
    expect(q.get("range")).toBe("7d");
    expect(before).toBeUndefined();
    expect(api.readOptions).toHaveBeenCalledTimes(1);
  });

  it("loads the next page when the list's end comes on screen", async () => {
    const io = installIntersectionObserver();
    api.listEvents
      .mockResolvedValueOnce({ items: [event(3), event(2)], next_before: "cursor-1" })
      .mockResolvedValueOnce({ items: [event(1)], next_before: null });
    renderTimeline();
    expect(await screen.findByText("action.number_3")).toBeInTheDocument();
    expect(api.listEvents).toHaveBeenCalledTimes(1);
    act(() => io.show(["end"]));
    expect(await screen.findByText("action.number_1")).toBeInTheDocument();
    expect(api.listEvents).toHaveBeenCalledTimes(2);
    const [q, before] = api.listEvents.mock.calls[1];
    expect(before).toBe("cursor-1");
    expect(q.get("limit")).toBe("50");
    expect(screen.getByText("action.number_3")).toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(4);
  });

  it("reloads the first page on Refresh, and not by itself", async () => {
    const user = userEvent.setup();
    renderTimeline();
    await screen.findByText("action.number_2");
    api.listEvents.mockResolvedValueOnce({ items: [event(5)], next_before: null });
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("action.number_5")).toBeInTheDocument();
    expect(api.listEvents).toHaveBeenCalledTimes(2);
    expect(api.listEvents.mock.calls[1][1]).toBeUndefined();
    expect(screen.queryByText("action.number_2")).not.toBeInTheDocument();
  });

  it("keeps today's search and its later pages while an event opens", async () => {
    const io = installIntersectionObserver();
    api.listEvents
      .mockResolvedValueOnce({ items: [event(3), event(2)], next_before: "cursor-1" })
      .mockResolvedValueOnce({ items: [event(1)], next_before: null });
    query("view=timeline&range=today");
    const { rerender } = renderTimeline();
    await screen.findByText("action.number_3");
    act(() => io.show(["end"]));
    await screen.findByText("action.number_1");

    vi.setSystemTime(Date.now() + 60_000);
    query("view=timeline&range=today&event=2");
    rerender(<EventTimeline basePath="/audit" baseQuery={{ view: "timeline" }} reader={READER} />);
    await screen.findByRole("dialog");

    expect(api.listEvents).toHaveBeenCalledTimes(2);
    expect(screen.getAllByRole("row", { hidden: true })).toHaveLength(4);
  });

  it("asks today's search again up to the new moment on Refresh", async () => {
    const user = userEvent.setup();
    query("view=timeline&range=today");
    renderTimeline();
    await screen.findByText("action.number_2");
    vi.setSystemTime(Date.now() + 60_000);
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(api.listEvents).toHaveBeenCalledTimes(2));
    const [first, second] = api.listEvents.mock.calls.map(([q]) => Date.parse(q.get("until") ?? ""));
    expect(second).toBeGreaterThan(first);
  });

  it("puts a clicked event in the address, keeping the base query", async () => {
    const user = userEvent.setup();
    query("view=timeline&risk=change");
    renderTimeline();
    await user.click(await screen.findByText("action.number_2"));
    expect(replace).toHaveBeenCalledWith("/audit?view=timeline&risk=change&event=2", { scroll: false });
  });

  it("opens the event of the address in the panel and closes it", async () => {
    const user = userEvent.setup();
    query("view=timeline&event=2");
    renderTimeline();
    const dialog = await screen.findByRole("dialog");
    expect(api.readEvent).toHaveBeenCalledWith(2);
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/audit?view=timeline", { scroll: false }));
  });

  it("writes a filter change to the address and drops a saved view", async () => {
    const user = userEvent.setup();
    query("tab=audit&saved=v1&risk=change");
    renderTimeline({ basePath: "/servers/srv-1", baseQuery: { tab: "audit" } });
    await screen.findByText("action.number_2");
    await user.type(screen.getByRole("searchbox", { name: "Search" }), "disk{Enter}");
    expect(replace).toHaveBeenCalledWith("/servers/srv-1?tab=audit&q=disk&risk=change", { scroll: false });
  });

  it("narrows to a person from a row", async () => {
    const user = userEvent.setup();
    renderTimeline();
    const row = (await screen.findByText("action.number_2")).closest("tr") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Ada Admin" }));
    expect(replace).toHaveBeenCalledWith("/audit?view=timeline&person=u-ada", { scroll: false });
  });

  it("narrows from the panel and closes it", async () => {
    const user = userEvent.setup();
    query("event=2");
    renderTimeline();
    const dialog = await screen.findByRole("dialog");
    await user.click(await within(dialog).findByRole("button", { name: "Only this person" }));
    expect(replace).toHaveBeenCalledWith("/audit?view=timeline&person=u-ada", { scroll: false });
  });

  it("shows the open event's chain in place of the Audit page's view", async () => {
    const user = userEvent.setup();
    api.readEvent.mockImplementation((seq) => Promise.resolve(event(seq, { context: { agent_session_id: "as-1" } })));
    query("view=ai&risk=change&event=2");
    renderTimeline({ baseQuery: { view: "ai" } });
    const dialog = await screen.findByRole("dialog");
    await user.click(await within(dialog).findByRole("button", { name: "Show the chain" }));
    expect(replace).toHaveBeenCalledWith("/audit?view=ai&chain=2", { scroll: false });
  });

  it("takes an Audit tab's event to its chain on the Audit page", async () => {
    const user = userEvent.setup();
    const push = vi.fn();
    vi.mocked(useRouter).mockReturnValue({ push, replace, refresh: vi.fn() } as unknown as ReturnType<
      typeof useRouter
    >);
    api.readEvent.mockImplementation((seq) => Promise.resolve(event(seq, { context: { agent_session_id: "as-1" } })));
    query("tab=audit&event=2");
    renderTimeline({ basePath: "/servers/srv-1", baseQuery: { tab: "audit" } });
    const dialog = await screen.findByRole("dialog");
    await user.click(await within(dialog).findByRole("button", { name: "Show the chain" }));
    expect(push).toHaveBeenCalledWith("/audit?chain=2");
    expect(replace).not.toHaveBeenCalled();
  });

  it("asks again when the address changes", async () => {
    const { rerender } = renderTimeline();
    await screen.findByText("action.number_2");
    query("result=failure");
    rerender(<EventTimeline basePath="/audit" baseQuery={{ view: "timeline" }} reader={READER} />);
    await waitFor(() => expect(api.listEvents).toHaveBeenCalledTimes(2));
    expect(api.listEvents.mock.calls[1][0].get("result")).toBe("failure");
  });

  it("shows a refusal's message", async () => {
    api.listEvents.mockRejectedValue(new ApiError(422, "search_too_short"));
    renderTimeline();
    expect(await screen.findByText("Each search word needs at least 3 letters.")).toBeInTheDocument();
  });

  it("says when no event matches", async () => {
    api.listEvents.mockResolvedValue({ items: [], next_before: null });
    renderTimeline();
    expect(await screen.findByText("No events match these filters")).toBeInTheDocument();
  });

  it("adds a column when asked", async () => {
    renderTimeline({ extraColumn: { title: "Cost", cell: (e) => `cost of ${e.seq}` } });
    expect(await screen.findByText("cost of 2")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Cost" })).toBeInTheDocument();
  });

  it("offers the saved views on the Audit page", async () => {
    renderTimeline();
    expect(await screen.findByRole("button", { name: "Views" })).toBeInTheDocument();
    expect(api.listSavedViews).toHaveBeenCalledTimes(1);
  });

  it("does not offer the saved views on an Audit tab elsewhere", async () => {
    renderTimeline({ basePath: "/servers/s1", baseQuery: { tab: "audit" }, fixed: { server: "s1" } });
    await screen.findByText("action.number_2");
    expect(screen.queryByRole("button", { name: "Views" })).not.toBeInTheDocument();
    expect(api.listSavedViews).not.toHaveBeenCalled();
  });

  it("keeps the open saved view when a filter changes, and shows that it changed", async () => {
    const user = userEvent.setup();
    query("view=timeline&saved=v1&risk=change");
    const { rerender } = renderTimeline();
    expect(await screen.findByText("Risky changes")).toBeInTheDocument();
    expect(screen.queryByText("Changed")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove Risk: Change" }));
    expect(replace).toHaveBeenCalledWith("/audit?view=timeline&saved=v1", { scroll: false });
    query("view=timeline&saved=v1");
    rerender(<EventTimeline basePath="/audit" baseQuery={{ view: "timeline" }} reader={READER} />);
    expect(await screen.findByText("Changed")).toBeInTheDocument();
  });

  it.each(["owner", "auditor"] as const)("offers the Export menu to the %s", async (role) => {
    renderTimeline({ reader: { role, userId: "u-1" } });
    expect(await screen.findByRole("button", { name: "Export" })).toBeInTheDocument();
  });

  it("does not offer the Export menu without a platform role", async () => {
    renderTimeline({ reader: { role: null, userId: "u-1" } });
    await screen.findByText("action.number_2");
    expect(screen.queryByRole("button", { name: "Export" })).not.toBeInTheDocument();
  });

  it("exports an Audit tab's events with its fixed filters", async () => {
    query("tab=audit&risk=destructive");
    renderTimeline({ basePath: "/servers/s1", baseQuery: { tab: "audit" }, fixed: { actor_type: "agent" } });
    expect(await screen.findByRole("button", { name: "Export" })).toBeInTheDocument();
    const q = exportMenu.query!();
    expect(q.get("actor_type")).toBe("agent");
    expect(q.get("risk")).toBe("destructive");
    expect(q.get("limit")).toBeNull();
  });
});
