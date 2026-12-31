import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { KbPage } from "@/components/kb/kb-page";
import type { Me } from "@/components/profile/profile-page";
import { switchesFor, type ServerGroup } from "@/lib/access";
import { apiFetch } from "@/lib/api";
import type { KbEntry, KbReview } from "@/lib/kb/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const STAGING = { id: "g-staging", name: "staging" } as ServerGroup;

const ADMIN: Me = {
  user: { id: "u1", name: "Mona", email: "mona@example.com", platform_role: null },
  password_changed_at: "2026-11-01T00:00:00Z",
  totp_confirmed_at: "2026-11-01T00:00:00Z",
  recovery_codes_left: 10,
  grants: [{ group_id: STAGING.id, group_name: STAGING.name, ...switchesFor("admin"), role: "admin" }],
};

function entry(id: string, title: string, over: Partial<KbEntry> = {}): KbEntry {
  return {
    id,
    group_id: STAGING.id,
    group_name: STAGING.name,
    type: "resolution",
    title,
    tags: [],
    servers: [],
    state: "unreviewed",
    stale: false,
    facts_out_of_date: false,
    worked_count: 0,
    last_verified: null,
    current_version: 1,
    author_type: "agent",
    author_name: "Claude Code session",
    redacted: 0,
    masked: 0,
    created_at: "2026-11-05T00:00:00Z",
    updated_at: "2026-11-05T00:00:00Z",
    can_manage: true,
    ...over,
  };
}

const FIRST = entry("e-1", "Nginx restarts after a reload");
const SECOND = entry("e-2", "Disk fills with old logs", { type: "runbook", group_id: null, group_name: null });
const STALE = entry("e-3", "Postgres profile", {
  type: "server_profile",
  state: "verified",
  stale: true,
  author_type: "human",
  author_name: "Ada",
  updated_at: "2026-01-10T00:00:00Z",
  last_verified: { at: "2026-01-10T00:00:00Z", by_name: "Ada", version: 1 },
});

const READY = entry("e-4", "Swap fills at night", { state: "verified", worked_count: 2 });

let review: KbReview;
let replace: ReturnType<typeof vi.fn>;

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init) => {
    if (path === "/auth/me") return ADMIN;
    if (path === "/server-groups") return [STAGING];
    if (path === "/servers") return [];
    if (path === "/kb/review") return review;
    if (path.startsWith("/kb/entries?") || path === "/kb/entries") return { items: [], has_more: false };
    const verify = /^\/kb\/entries\/([^/]+)\/verify$/.exec(path);
    if (verify) {
      const at = { at: "2026-11-06T00:00:00Z", by_name: "Mona", version: 1 };
      review = {
        unreviewed: review.unreviewed.filter((e) => e.id !== verify[1]),
        stale: review.stale.filter((e) => e.id !== verify[1]),
        ready_to_promote: review.ready_to_promote.map((e) =>
          e.id === verify[1] ? { ...e, state: "verified", last_verified: at } : e,
        ),
      };
      return { ...FIRST, state: "verified" };
    }
    const read = /^\/kb\/entries\/([^/]+)$/.exec(path);
    if (read && init?.method === undefined) {
      const known = [...review.unreviewed, ...review.stale, ...review.ready_to_promote, FIRST, SECOND, STALE];
      const found = known.find((e) => e.id === read[1])!;
      return { ...found, body: `Body of ${found.title}`, promoted_to: null };
    }
    throw new Error(`unexpected ${path}`);
  });
}

function calls(path: string): number {
  return vi.mocked(apiFetch).mock.calls.filter(([p]) => p === path).length;
}

function pane(): HTMLElement {
  return screen.getByRole("region", { name: "Entry under review" });
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  review = { unreviewed: [FIRST, SECOND], stale: [STALE], ready_to_promote: [] };
  replace = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams("view=review") as unknown as ReturnType<typeof useSearchParams>,
  );
  mockApi();
});

describe("ReviewQueue", () => {
  it("lists the unreviewed entries and those verified long ago", async () => {
    render(<KbPage />);

    const unreviewed = await screen.findByRole("list", { name: "Unreviewed" });
    const rows = within(unreviewed).getAllByRole("button");
    expect(rows.map((row) => within(row).getByText(/Nginx|Disk/).textContent)).toEqual([
      FIRST.title,
      SECOND.title,
    ]);
    expect(rows[0]).toHaveTextContent("staging");
    expect(rows[0]).toHaveTextContent("Resolution");
    expect(rows[0]).toHaveTextContent("Claude Code session");
    expect(rows[0]).toHaveTextContent("5 Nov 2026");
    expect(rows[1]).toHaveTextContent("Platform");
    expect(rows[1]).toHaveTextContent("Runbook");
    const stale = screen.getByRole("list", { name: "Verified long ago" });
    expect(within(stale).getByRole("button")).toHaveTextContent(STALE.title);
    expect(within(stale).getByRole("button")).toHaveTextContent("Server profile");
    expect(within(stale).getByRole("button")).toHaveTextContent("10 Jan 2026");
  });

  it("selects the first row and loads its pane", async () => {
    render(<KbPage />);

    const first = await screen.findByRole("button", { name: new RegExp(FIRST.title) });
    expect(first).toHaveAttribute("aria-current", "true");
    expect(await within(pane()).findByRole("heading", { name: FIRST.title })).toBeInTheDocument();
  });

  it("loads the pane of a selected row and keeps the selection in the address", async () => {
    const user = userEvent.setup();
    render(<KbPage />);

    await user.click(await screen.findByRole("button", { name: new RegExp(STALE.title) }));
    expect(await within(pane()).findByRole("heading", { name: STALE.title })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: new RegExp(STALE.title) })).toHaveAttribute("aria-current", "true");
    expect(replace).toHaveBeenLastCalledWith("/knowledge-base?view=review&entry=e-3", { scroll: false });
    expect(within(pane()).getByRole("button", { name: "Verify again" })).toBeInTheDocument();
  });

  it("opens the entry named in the address", async () => {
    vi.mocked(useSearchParams).mockReturnValue(
      new URLSearchParams("view=review&entry=e-2") as unknown as ReturnType<typeof useSearchParams>,
    );
    render(<KbPage />);

    expect(await within(await screen.findByRole("region", { name: "Entry under review" })).findByRole("heading", {
      name: SECOND.title,
    })).toBeInTheDocument();
  });

  it("drops a verified row, selects the next one and updates the tab's count", async () => {
    const user = userEvent.setup();
    render(<KbPage />);

    const tab = await screen.findByRole("tab", { name: /Review queue/ });
    expect(await within(tab).findByText("3")).toBeInTheDocument();
    await within(await screen.findByRole("region", { name: "Entry under review" })).findByRole("heading", {
      name: FIRST.title,
    });
    await user.click(within(pane()).getByRole("button", { name: "Verify" }));

    await waitFor(() => expect(screen.queryByRole("button", { name: new RegExp(FIRST.title) })).toBeNull());
    expect(calls("/kb/review")).toBe(2);
    expect(within(tab).getByText("2")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: new RegExp(SECOND.title) })).toHaveAttribute("aria-current", "true");
    expect(await within(pane()).findByRole("heading", { name: SECOND.title })).toBeInTheDocument();
  });

  it("lists the resolutions ready to promote last, and offers to promote the selected one", async () => {
    review = { ...review, ready_to_promote: [READY] };
    const user = userEvent.setup();
    render(<KbPage />);

    const ready = await screen.findByRole("list", { name: "Ready to promote" });
    expect(screen.getAllByRole("list").map((list) => list.getAttribute("aria-label"))).toEqual([
      "Unreviewed",
      "Verified long ago",
      "Ready to promote",
    ]);
    await user.click(within(ready).getByRole("button", { name: new RegExp(READY.title) }));
    expect(replace).toHaveBeenLastCalledWith("/knowledge-base?view=review&entry=e-4", { scroll: false });
    expect(await within(pane()).findByRole("link", { name: "Promote to runbook" })).toHaveAttribute(
      "href",
      "/knowledge-base/new?from=e-4",
    );
    expect(within(pane()).getByRole("button", { name: "Verify again" })).toBeInTheDocument();
  });

  it("shows an entry of two lists once, in the first", async () => {
    const both = { ...FIRST, worked_count: 2 };
    review = { unreviewed: [both, SECOND], stale: [STALE], ready_to_promote: [both, READY] };
    render(<KbPage />);

    const ready = await screen.findByRole("list", { name: "Ready to promote" });
    expect(within(ready).getAllByRole("button")).toHaveLength(1);
    expect(within(ready).getByRole("button")).toHaveTextContent(READY.title);
    const unreviewed = screen.getByRole("list", { name: "Unreviewed" });
    expect(within(unreviewed).getByRole("button", { name: new RegExp(FIRST.title) })).toBeInTheDocument();
    const tab = screen.getByRole("tab", { name: /Review queue/ });
    expect(within(tab).getByText("4")).toBeInTheDocument();
  });

  it("is not empty with only a resolution ready to promote", async () => {
    review = { unreviewed: [], stale: [], ready_to_promote: [READY] };
    render(<KbPage />);

    expect(await screen.findByRole("button", { name: new RegExp(READY.title) })).toHaveAttribute(
      "aria-current",
      "true",
    );
    expect(screen.queryByText("Nothing waits for review.")).toBeNull();
  });

  it("reads an entry again that stays in the queue once verified, as it is ready to promote", async () => {
    const both = { ...FIRST, worked_count: 2 };
    review = { unreviewed: [both], stale: [], ready_to_promote: [both] };
    const user = userEvent.setup();
    render(<KbPage />);

    await screen.findByRole("list", { name: "Unreviewed" });
    await user.click(await within(pane()).findByRole("button", { name: "Verify" }));

    expect(await screen.findByRole("list", { name: "Ready to promote" })).toBeInTheDocument();
    expect(await within(pane()).findByRole("button", { name: "Verify again" })).toBeInTheDocument();
    expect(within(pane()).queryByText("UNREVIEWED")).toBeNull();
    expect(within(pane()).getByRole("link", { name: "Promote to runbook" })).toBeInTheDocument();
  });

  it("says when nothing waits for review", async () => {
    review = { unreviewed: [], stale: [], ready_to_promote: [] };
    render(<KbPage />);

    expect(await screen.findByText("Nothing waits for review.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Entry under review" })).not.toBeInTheDocument();
  });
});
