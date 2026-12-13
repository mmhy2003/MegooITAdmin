import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SessionList } from "@/components/assistant/session-list";
import { useRefresh } from "@/hooks/use-refresh";
import { listSessions, type SessionItem, type SessionPage } from "@/lib/assistant/api";

vi.mock("@/lib/assistant/api", async (orig) => ({
  ...(await orig<typeof import("@/lib/assistant/api")>()),
  listSessions: vi.fn(),
}));
vi.mock("@/hooks/use-refresh", () => ({ useRefresh: vi.fn() }));

function item(id: string, extra: Partial<SessionItem> = {}): SessionItem {
  return {
    id,
    title: `Chat ${id}`,
    profile_name: "Ops",
    model: "gpt-x",
    started_at: "2026-12-13T10:00:00Z",
    ended_at: null,
    last_message_at: "2026-12-13T10:05:00Z",
    state: "idle",
    ...extra,
  };
}

const FIRST: SessionPage = {
  items: [
    item("s1", { state: "working" }),
    item("s2", { title: null, profile_name: "Reader", state: "waiting_approval" }),
    item("s3", { state: "idle" }),
    item("s4", { state: "ended", ended_at: "2026-12-13T11:00:00Z" }),
  ],
  next_before: "2026-12-13T09:00:00Z",
};
const SECOND: SessionPage = {
  items: [item("s5", { title: "Older", last_message_at: "2026-12-13T08:00:00Z" })],
  next_before: null,
};

beforeEach(() => {
  vi.mocked(listSessions).mockReset();
  vi.mocked(useRefresh).mockReset();
  vi.mocked(listSessions).mockImplementation(async (before?: string) => (before === undefined ? FIRST : SECOND));
});

afterEach(() => {
  vi.restoreAllMocks();
});

function renderList(props: Partial<Parameters<typeof SessionList>[0]> = {}) {
  const onSelect = vi.fn();
  const onNewChat = vi.fn();
  render(<SessionList selectedId={null} onSelect={onSelect} onNewChat={onNewChat} reload={0} {...props} />);
  return { onSelect, onNewChat, user: userEvent.setup() };
}

function itemNamed(name: RegExp) {
  return screen.getByRole("button", { name });
}

describe("SessionList", () => {
  it("shows each session with its title, profile and state", async () => {
    renderList();
    const first = await screen.findByRole("button", { name: /Chat s1/ });
    expect(within(first).getByText("Ops")).toBeInTheDocument();
    expect(within(first).getByText("Working")).toBeInTheDocument();
    const untitled = itemNamed(/Untitled/);
    expect(within(untitled).getByText("Reader")).toBeInTheDocument();
    expect(within(untitled).getByText("Waiting for approval")).toBeInTheDocument();
    expect(within(itemNamed(/Chat s3/)).getByText("Idle")).toBeInTheDocument();
    expect(within(itemNamed(/Chat s4/)).getByText("Ended")).toBeInTheDocument();
    expect(listSessions).toHaveBeenCalledWith(undefined);
  });

  it("marks the selected session and selects another on a click", async () => {
    const { onSelect, user } = renderList({ selectedId: "s3" });
    await screen.findByRole("button", { name: /Chat s1/ });
    expect(itemNamed(/Chat s3/)).toHaveAttribute("aria-current", "true");
    expect(itemNamed(/Chat s1/)).not.toHaveAttribute("aria-current");
    await user.click(itemNamed(/Chat s1/));
    expect(onSelect).toHaveBeenCalledWith("s1");
  });

  it("loads more from next_before, and hides the button on the last page", async () => {
    const { user } = renderList();
    await user.click(await screen.findByRole("button", { name: "Load more" }));
    expect(listSessions).toHaveBeenLastCalledWith("2026-12-13T09:00:00Z");
    expect(await screen.findByRole("button", { name: /Older/ })).toBeInTheDocument();
    expect(itemNamed(/Chat s1/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  it("re-reads the first page on refresh and keeps the older pages loaded", async () => {
    const { user } = renderList();
    await user.click(await screen.findByRole("button", { name: "Load more" }));
    await screen.findByRole("button", { name: /Older/ });
    expect(vi.mocked(useRefresh).mock.lastCall?.[1]).toBe(true);
    vi.mocked(listSessions).mockResolvedValueOnce({ ...FIRST, items: [item("s0", { title: "Newest" }), ...FIRST.items] });
    await act(async () => vi.mocked(useRefresh).mock.lastCall![0]());
    expect(listSessions).toHaveBeenLastCalledWith(undefined);
    const titles = screen.getAllByRole("button", { name: /Newest|Chat|Untitled|Older/ }).map((b) => b.textContent);
    expect(titles[0]).toContain("Newest");
    expect(titles.at(-1)).toContain("Older");
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  it("re-reads when reload changes", async () => {
    const onSelect = vi.fn();
    const { rerender } = render(<SessionList selectedId={null} onSelect={onSelect} onNewChat={null} reload={0} />);
    await screen.findByRole("button", { name: /Chat s1/ });
    expect(listSessions).toHaveBeenCalledTimes(1);
    rerender(<SessionList selectedId={null} onSelect={onSelect} onNewChat={null} reload={1} />);
    await act(async () => {});
    expect(listSessions).toHaveBeenCalledTimes(2);
  });

  it("offers New chat, and none when the person may not start one", async () => {
    const { onNewChat, user } = renderList();
    await user.click(screen.getByRole("button", { name: "New chat" }));
    expect(onNewChat).toHaveBeenCalled();
  });

  it("has no New chat without onNewChat, and says when there is no session", async () => {
    vi.mocked(listSessions).mockResolvedValue({ items: [], next_before: null });
    renderList({ onNewChat: null });
    expect(await screen.findByText("No agent sessions yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
  });
});
