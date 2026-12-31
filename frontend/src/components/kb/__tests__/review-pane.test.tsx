import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ReviewPane } from "@/components/kb/review-pane";
import { ApiError, apiFetch } from "@/lib/api";
import type { KbEntryDetail, KbVersionDetail } from "@/lib/kb/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));

function detail(over: Partial<KbEntryDetail> = {}): KbEntryDetail {
  return {
    id: "e1",
    group_id: "g-staging",
    group_name: "staging",
    type: "resolution",
    title: "Nginx restarts",
    tags: [],
    servers: [],
    state: "unreviewed",
    stale: false,
    facts_out_of_date: false,
    worked_count: 0,
    last_verified: { at: "2026-11-01T00:00:00Z", by_name: "Ada", version: 1 },
    current_version: 3,
    author_type: "agent",
    author_name: "Claude Code session",
    redacted: 0,
    masked: 0,
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-05T00:00:00Z",
    can_manage: true,
    body: "# Nginx\nrestart\nok",
    facts: null,
    worked: [],
    commands: [],
    agent_session: null,
    promoted_from: null,
    promoted_to: null,
    ...over,
  };
}

const VERIFIED_BODY = "# Nginx\nreload\nok";

function mockApi(entry: KbEntryDetail) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/kb/entries/e1") return entry;
    if (path === "/kb/entries/e1/versions/1") return { number: 1, body: VERIFIED_BODY } as KbVersionDetail;
    if (path === "/kb/entries/e1/verify") return { ...entry, state: "verified" };
    if (path === "/kb/entries/e1/restore") return { ...entry, current_version: 4 };
    throw new Error(`unexpected ${path}`);
  });
}

function posts(): [string, unknown][] {
  return vi
    .mocked(apiFetch)
    .mock.calls.filter(([, init]) => init?.method !== undefined)
    .map(([path, init]) => [path, init?.body]);
}

let onDone: ReturnType<typeof vi.fn<(id: string) => void>>;

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  onDone = vi.fn<(id: string) => void>();
});

describe("ReviewPane", () => {
  it("shows what changed since the last verified version", async () => {
    mockApi(detail());
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    const diff = await screen.findByTestId("version-diff");
    const lines = Array.from(diff.querySelectorAll("[data-kind]")).map((line) => line.textContent);
    expect(lines).toEqual(["  # Nginx", "- reload", "+ restart", "  ok"]);
    expect(screen.getByRole("tab", { name: "Changes" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(/since version 1 was verified/)).toBeInTheDocument();
  });

  it("says a new entry has nothing verified to compare with", async () => {
    mockApi(detail({ last_verified: null, current_version: 1 }));
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    expect(await screen.findByText("A new entry: nothing verified to compare with.")).toBeInTheDocument();
    expect(screen.queryByTestId("version-diff")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Restore/ })).not.toBeInTheDocument();
  });

  it("says the entry's group, type and author, with AI beside an agent's name", async () => {
    mockApi(detail());
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    const line = await screen.findByText(/Written by/);
    expect(line).toHaveTextContent("staging · Resolution · Written by AIClaude Code session");
  });

  it("marks what the platform wrote with PLATFORM", async () => {
    mockApi(
      detail({
        type: "server_profile",
        group_id: null,
        group_name: null,
        author_type: "platform",
        author_name: "MegooITAdmin",
      }),
    );
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    const line = await screen.findByText(/Written by/);
    expect(line).toHaveTextContent("Platform · Server profile · Written by PLATFORMMegooITAdmin");
  });

  it("shows the full text", async () => {
    mockApi(detail());
    const user = userEvent.setup();
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    await user.click(await screen.findByRole("tab", { name: "Full text" }));
    expect(screen.getByRole("heading", { name: "Nginx" })).toBeInTheDocument();
    expect(screen.queryByTestId("version-diff")).not.toBeInTheDocument();
  });

  it("verifies the current version, then says it is done", async () => {
    mockApi(detail());
    const user = userEvent.setup();
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    await user.click(await screen.findByRole("button", { name: "Verify" }));
    expect(posts()).toEqual([["/kb/entries/e1/verify", { version: 3 }]]);
    expect(onDone).toHaveBeenCalledWith("e1");
  });

  it("restores the last verified version over the current one", async () => {
    mockApi(detail());
    const user = userEvent.setup();
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    await user.click(await screen.findByRole("button", { name: "Restore v1" }));
    expect(posts()).toEqual([["/kb/entries/e1/restore", { version: 1, base_version: 3 }]]);
    expect(onDone).toHaveBeenCalledWith("e1");
  });

  it("links Edit to the editor and deletes after asking", async () => {
    mockApi(detail());
    const answer = vi.mocked(apiFetch).getMockImplementation()!;
    vi.mocked(apiFetch).mockImplementation(async (path, init) =>
      init?.method === "DELETE" ? undefined : answer(path, init),
    );
    const user = userEvent.setup();
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    expect(await screen.findByRole("link", { name: "Edit" })).toHaveAttribute("href", "/knowledge-base/e1/edit");
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
    expect(posts()).toEqual([["/kb/entries/e1", undefined]]);
    expect(onDone).toHaveBeenCalledWith("e1");
  });

  it("offers a stale entry Verify again and Edit only", async () => {
    const stale = detail({
      state: "verified",
      stale: true,
      author_type: "human",
      current_version: 2,
      last_verified: { at: "2026-01-01T00:00:00Z", by_name: "Ada", version: 2 },
    });
    mockApi(stale);
    const user = userEvent.setup();
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    expect(await screen.findByText("Nothing changed since version 2 was verified.")).toBeInTheDocument();
    const actions = screen.getByRole("group", { name: "Actions" });
    expect(Array.from(actions.querySelectorAll("a, button")).map((a) => a.textContent)).toEqual([
      "Verify again",
      "Edit",
    ]);
    await user.click(screen.getByRole("button", { name: "Verify again" }));
    expect(posts()).toEqual([["/kb/entries/e1/verify", { version: 2 }]]);
  });

  it("offers to promote a resolution that worked twice, beside Verify", async () => {
    mockApi(detail({ worked_count: 2 }));
    const { unmount } = render(<ReviewPane entryId="e1" onDone={onDone} />);

    const promote = await screen.findByRole("link", { name: "Promote to runbook" });
    expect(promote).toHaveAttribute("href", "/knowledge-base/new?from=e1");
    expect(promote.previousElementSibling).toBe(screen.getByRole("button", { name: "Verify" }));
    unmount();

    mockApi(detail({ worked_count: 1 }));
    render(<ReviewPane entryId="e1" onDone={onDone} />);
    await screen.findByRole("button", { name: "Verify" });
    expect(screen.queryByRole("link", { name: "Promote to runbook" })).toBeNull();
  });

  it("says the entry changed when a verify meets a newer version", async () => {
    mockApi(detail());
    const answer = vi.mocked(apiFetch).getMockImplementation()!;
    vi.mocked(apiFetch).mockImplementation(async (path, init) => {
      if (path === "/kb/entries/e1/verify") throw new ApiError(409, "version_conflict");
      return answer(path, init);
    });
    const user = userEvent.setup();
    render(<ReviewPane entryId="e1" onDone={onDone} />);

    await user.click(await screen.findByRole("button", { name: "Verify" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This entry changed. Reload to see the new version.");
    expect(onDone).not.toHaveBeenCalled();
  });
});
