import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SessionsList } from "@/components/audit/sessions-list";
import { formatTime } from "@/components/profile/profile-page";
import { ApiError, apiFetch } from "@/lib/api";
import type { RemoteSession, SessionList } from "@/lib/remote-sessions";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const LIVE: RemoteSession = {
  id: "s-live",
  user_id: "u-ada",
  user_name: "Ada Admin",
  server_id: "srv-db",
  server_name: "db-01",
  protocol: "ssh",
  server_group_id: "g-production",
  group_name: "production",
  account: "deploy",
  reason: null,
  source_ip: "10.0.0.5",
  started_at: "2026-11-30T09:00:00Z",
  ended_at: null,
  end_reason: null,
  exit_status: null,
  ended_by_name: null,
  end_note: null,
  recording_state: "live",
  recording_bytes: null,
  recording_until: null,
};

const ENDED: RemoteSession = {
  ...LIVE,
  id: "s-ended",
  user_id: "u-ben",
  user_name: "Ben Operator",
  server_id: "srv-app",
  server_name: "app-01",
  protocol: "ssh",
  account: "root",
  started_at: "2026-11-29T09:00:00Z",
  ended_at: "2026-11-29T09:42:05Z",
  end_reason: "terminated",
  ended_by_name: "Olive Owner",
  recording_state: "available",
  recording_bytes: 2048,
  recording_until: "2027-02-27",
};

const OLDER: RemoteSession = {
  ...ENDED,
  id: "s-older",
  started_at: "2026-11-01T09:00:00Z",
  ended_at: "2026-11-01T09:00:30Z",
  end_reason: "exited",
  recording_state: "deleted",
};

const PEOPLE = [
  { id: "u-ada", name: "Ada Admin" },
  { id: "u-ben", name: "Ben Operator" },
];

function page(items: RemoteSession[], has_more = false): SessionList {
  return { items, has_more, people: PEOPLE, servers: ["app-01", "db-01"] };
}

function mockList(pages: Record<string, SessionList> = {}) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (Object.hasOwn(pages, path)) return pages[path];
    if (path.startsWith("/remote-sessions")) return page([LIVE, ENDED]);
    throw new Error(`unexpected ${path}`);
  });
}

function listPaths(): string[] {
  return vi.mocked(apiFetch).mock.calls.map(([path]) => path);
}

async function choose(select: string, option: string) {
  await userEvent.click(screen.getByRole("combobox", { name: select }));
  await userEvent.click(await screen.findByRole("option", { name: option }));
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("SessionsList", () => {
  it("shows each session's facts, linked to its page", async () => {
    mockList();
    render(<SessionsList role="owner" />);

    const live = await screen.findByRole("row", { name: /Ada Admin/ });
    expect(live).toHaveTextContent("db-01");
    expect(live).toHaveTextContent("deploy");
    expect(live).toHaveTextContent(formatTime(LIVE.started_at));
    expect(within(live).getAllByText("Live").length).toBeGreaterThan(0);
    expect(within(live).getByRole("link", { name: "Ada Admin" })).toHaveAttribute("href", "/audit/sessions/s-live");

    const ended = screen.getByRole("row", { name: /Ben Operator/ });
    expect(ended).toHaveTextContent("app-01");
    expect(ended).toHaveTextContent("root");
    expect(ended).toHaveTextContent("42:05");
    expect(ended).toHaveTextContent("Ended by an Owner");
    expect(ended).toHaveTextContent("Available");
    expect(within(ended).getByRole("link", { name: "Ben Operator" })).toHaveAttribute(
      "href",
      "/audit/sessions/s-ended",
    );
    expect(apiFetch).toHaveBeenCalledWith("/remote-sessions", { background: false });
  });

  it("gives the Owner Watch and End on a live row only", async () => {
    mockList();
    render(<SessionsList role="owner" />);

    const live = await screen.findByRole("row", { name: /Ada Admin/ });
    expect(within(live).getByRole("link", { name: "Watch" })).toHaveAttribute("href", "/audit/sessions/s-live");
    expect(within(live).getByRole("button", { name: "End" })).toBeInTheDocument();

    const ended = screen.getByRole("row", { name: /Ben Operator/ });
    expect(within(ended).queryByRole("link", { name: "Watch" })).not.toBeInTheDocument();
    expect(within(ended).queryByRole("button", { name: "End" })).not.toBeInTheDocument();
  });

  it("gives the Auditor no Watch or End", async () => {
    mockList();
    render(<SessionsList role="auditor" />);

    expect(await screen.findByRole("row", { name: /Ada Admin/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Watch" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "End" })).not.toBeInTheDocument();
  });

  it("ends a live session from its row and reads the list again", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/remote-sessions/s-live/terminate") return { closed: true };
      return page([LIVE, ENDED]);
    });
    render(<SessionsList role="owner" />);

    const live = await screen.findByRole("row", { name: /Ada Admin/ });
    await userEvent.click(within(live).getByRole("button", { name: "End" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Ada Admin");
    await userEvent.click(within(dialog).getByRole("button", { name: "End session" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(listPaths().filter((p) => p === "/remote-sessions")).toHaveLength(2);
  });

  it("reads the list again with each filter", async () => {
    mockList();
    render(<SessionsList role="owner" />);
    await screen.findByRole("row", { name: /Ada Admin/ });

    await choose("State", "Live");
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions?state=live", { background: false }),
    );

    await choose("Person", "Ben Operator");
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions?state=live&person=u-ben", { background: false }),
    );

    await choose("Server", "app-01");
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions?state=live&person=u-ben&server=app-01", {
        background: false,
      }),
    );

    fireEvent.change(screen.getByLabelText("Since"), { target: { value: "2026-11-20" } });
    const since = new URLSearchParams({ since: new Date("2026-11-20T00:00").toISOString() }).toString();
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith(`/remote-sessions?state=live&person=u-ben&server=app-01&${since}`, {
        background: false,
      }),
    );

    await choose("State", "Ended");
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith(`/remote-sessions?state=ended&person=u-ben&server=app-01&${since}`, {
        background: false,
      }),
    );

    await choose("State", "All");
    await choose("Person", "Everyone");
    await choose("Server", "All servers");
    fireEvent.change(screen.getByLabelText("Since"), { target: { value: "" } });
    await waitFor(() => expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions", { background: false }));
  });

  it("shows each session's type", async () => {
    mockList({ "/remote-sessions": page([LIVE, { ...ENDED, protocol: "rdp" }, { ...OLDER, protocol: "vnc" }]) });
    render(<SessionsList role="owner" />);

    const live = await screen.findByRole("row", { name: /Ada Admin/ });
    expect(screen.getByRole("columnheader", { name: "Type" })).toBeInTheDocument();
    expect(within(live).getByText("SSH")).toBeInTheDocument();
    const [rdp, vnc] = screen.getAllByRole("row", { name: /Ben Operator/ });
    expect(within(rdp).getByText("RDP")).toBeInTheDocument();
    expect(within(vnc).getByText("VNC")).toBeInTheDocument();
  });

  it("reads the list again with the type filter", async () => {
    mockList();
    render(<SessionsList role="owner" />);
    await screen.findByRole("row", { name: /Ada Admin/ });

    await choose("Type", "Desktops");
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions?type=desktop", { background: false }),
    );

    await choose("State", "Live");
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions?state=live&type=desktop", { background: false }),
    );

    await choose("Type", "Terminals");
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions?state=live&type=terminal", { background: false }),
    );

    await choose("Type", "All");
    await waitFor(() =>
      expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions?state=live", { background: false }),
    );
  });

  it("says no session matches the type filter", async () => {
    mockList({ "/remote-sessions?type=desktop": page([]) });
    render(<SessionsList role="owner" />);
    await screen.findByRole("row", { name: /Ada Admin/ });

    await choose("Type", "Desktops");

    expect(await screen.findByText("No session matches these filters.")).toBeInTheDocument();
  });

  it("loads the next page with More", async () => {
    mockList({
      "/remote-sessions": page([LIVE, ENDED], true),
      "/remote-sessions?page=2": page([OLDER]),
    });
    render(<SessionsList role="owner" />);
    await screen.findByRole("row", { name: /Ada Admin/ });

    await userEvent.click(screen.getByRole("button", { name: "More" }));

    expect(await screen.findByText("Deleted after retention")).toBeInTheDocument();
    expect(screen.getAllByRole("row", { name: /Ben Operator/ })).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/remote-sessions?page=2", { background: false });
  });

  it("reads the list again every 10 seconds in the background", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    mockList();
    render(<SessionsList role="owner" />);
    await screen.findByRole("row", { name: /Ada Admin/ });

    vi.mocked(apiFetch).mockResolvedValue(page([ENDED]));
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });

    expect(apiFetch).toHaveBeenLastCalledWith("/remote-sessions", { background: true });
    await waitFor(() => expect(screen.queryByRole("row", { name: /Ada Admin/ })).not.toBeInTheDocument());
    expect(screen.getByRole("row", { name: /Ben Operator/ })).toBeInTheDocument();
  });

  it("keeps the rows and shows no error when a background read fails", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    mockList();
    render(<SessionsList role="owner" />);
    await screen.findByRole("row", { name: /Ada Admin/ });

    vi.mocked(apiFetch).mockRejectedValue(new ApiError(0, "unreachable"));
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });

    expect(screen.getByRole("row", { name: /Ada Admin/ })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows an error when the list cannot be read", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(0, "unreachable"));
    render(<SessionsList role="owner" />);

    expect(await screen.findByRole("alert")).toHaveTextContent("The server is not answering. Try again in a moment.");
  });
});
