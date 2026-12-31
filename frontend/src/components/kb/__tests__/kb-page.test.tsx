import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { KbPage } from "@/components/kb/kb-page";
import type { Me } from "@/components/profile/profile-page";
import { switchesFor, type GrantOut, type ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import type { KbHit, KbPage as Page, KbReview } from "@/lib/kb/api";
import type { Server } from "@/lib/servers";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const STAGING = { id: "g-staging", name: "staging" } as ServerGroup;
const WEB = { id: "s-web", name: "web-01", group_id: STAGING.id } as Server;

function grant(role: "admin" | "operator"): GrantOut {
  return { group_id: STAGING.id, group_name: STAGING.name, ...switchesFor(role), role };
}

function me(platformRole: "owner" | "auditor" | null, grants: GrantOut[] = []): Me {
  return {
    user: { id: "u1", name: "Mona", email: "mona@example.com", platform_role: platformRole },
    password_changed_at: "2026-11-01T00:00:00Z",
    totp_confirmed_at: "2026-11-01T00:00:00Z",
    recovery_codes_left: 10,
    grants,
  };
}

const OWNER = me("owner");
const ADMIN = me(null, [grant("admin")]);
const OPERATOR = me(null, [grant("operator")]);
const AUDITOR = me("auditor");

function entry(id: string, title: string, over: Partial<KbHit> = {}): KbHit {
  return {
    id,
    group_id: STAGING.id,
    group_name: STAGING.name,
    type: "resolution",
    title,
    tags: [],
    servers: [],
    state: "verified",
    stale: false,
    facts_out_of_date: false,
    worked_count: 0,
    last_verified: null,
    current_version: 1,
    author_type: "human",
    author_name: "Ada",
    redacted: 0,
    masked: 0,
    created_at: "2026-11-05T00:00:00Z",
    updated_at: "2026-11-05T00:00:00Z",
    can_manage: false,
    excerpt: null,
    ...over,
  };
}

const AGENT = entry("e-agent", "Nginx restarts after a reload", { state: "unreviewed", author_type: "agent" });
const STALE = entry("e-stale", "Postgres profile", { stale: true });
const REVIEW: KbReview = { unreviewed: [AGENT, entry("e-2", "Another")], stale: [STALE], ready_to_promote: [] };

let replace: ReturnType<typeof vi.fn>;
let push: ReturnType<typeof vi.fn>;

function mockApi({
  who = OWNER,
  pages = [{ items: [AGENT, STALE], has_more: false }] as Page[],
  review = REVIEW,
} = {}) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/auth/me") return who;
    if (path === "/server-groups") return [STAGING];
    if (path === "/servers") return [WEB];
    if (path === "/kb/review") return review;
    if (path.startsWith("/kb/entries")) {
      const page = Number(new URLSearchParams(path.split("?")[1]).get("page") ?? "1");
      return pages[page - 1];
    }
    throw new Error(`unexpected ${path}`);
  });
}

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

function calls(prefix: string): string[] {
  return vi
    .mocked(apiFetch)
    .mock.calls.map(([path]) => path)
    .filter((path) => path.startsWith(prefix));
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  replace = vi.fn();
  push = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push, replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  query("");
});

describe("KbPage", () => {
  it("shows an Operator the entries, with no New entry and no Review queue", async () => {
    mockApi({ who: OPERATOR });
    render(<KbPage />);

    expect(await screen.findByRole("link", { name: AGENT.title })).toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Entries"]);
    expect(screen.queryByRole("link", { name: /New entry/ })).not.toBeInTheDocument();
    expect(calls("/kb/review")).toEqual([]);
  });

  it("shows an Auditor no New entry and no Review queue", async () => {
    mockApi({ who: AUDITOR });
    render(<KbPage />);

    expect(await screen.findByRole("link", { name: AGENT.title })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: /Review queue/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /New entry/ })).not.toBeInTheDocument();
  });

  it("shows an Admin New entry and the Review queue with its count", async () => {
    mockApi({ who: ADMIN });
    render(<KbPage />);

    const tab = await screen.findByRole("tab", { name: /Review queue/ });
    expect(await within(tab).findByText("3")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Entries" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("link", { name: /New entry/ })).toHaveAttribute("href", "/knowledge-base/new");
  });

  it("counts each entry of the review queue once, those ready to promote too", async () => {
    mockApi({ who: ADMIN, review: { ...REVIEW, ready_to_promote: [AGENT, STALE, entry("e-ready", "Swap fills")] } });
    render(<KbPage />);

    const tab = await screen.findByRole("tab", { name: /Review queue/ });
    expect(await within(tab).findByText("4")).toBeInTheDocument();
  });

  it("shows the Owner New entry and the Review queue", async () => {
    mockApi({ who: OWNER });
    render(<KbPage />);

    expect(await screen.findByRole("tab", { name: /Review queue/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /New entry/ })).toBeInTheDocument();
  });

  it("lists an agent's unreviewed entry and a stale one with their badges", async () => {
    mockApi();
    render(<KbPage />);

    const agent = within(await screen.findByRole("row", { name: new RegExp(AGENT.title) }));
    expect(agent.getByText("AI-WRITTEN")).toBeInTheDocument();
    expect(agent.getByText("UNREVIEWED")).toBeInTheDocument();
    const stale = within(screen.getByRole("row", { name: new RegExp(STALE.title) }));
    expect(stale.getByText("VERIFIED")).toBeInTheDocument();
    expect(stale.getByText("STALE")).toBeInTheDocument();
  });

  it("reads the filters of the address", async () => {
    query("type=runbook&q=nginx");
    mockApi();
    render(<KbPage />);

    await screen.findByRole("link", { name: AGENT.title });
    expect(calls("/kb/entries")).toEqual(["/kb/entries?q=nginx&type=runbook"]);
  });

  it("says a search's results are the best match first, with where the words are", async () => {
    query("q=disk");
    const found = entry("e-disk", "Full volume", { excerpt: [{ text: "disk", match: true }] });
    mockApi({ pages: [{ items: [found], has_more: false }] });
    render(<KbPage />);

    expect(await screen.findByText("Best match first")).toBeInTheDocument();
    expect(screen.getByText("disk", { selector: "mark" })).toBeInTheDocument();
  });

  it("says nothing of a best match without a search", async () => {
    query("type=runbook");
    mockApi();
    render(<KbPage />);

    await screen.findByRole("link", { name: AGENT.title });
    expect(screen.queryByText("Best match first")).not.toBeInTheDocument();
  });

  it("puts a search and a type in the address", async () => {
    mockApi();
    const user = userEvent.setup();
    const { rerender } = render(<KbPage />);
    await screen.findByRole("link", { name: AGENT.title });

    await user.type(screen.getByRole("searchbox", { name: "Search" }), "nginx{Enter}");
    expect(replace).toHaveBeenLastCalledWith("/knowledge-base?q=nginx");

    query("q=nginx");
    rerender(<KbPage />);
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "Runbook" }));
    expect(replace).toHaveBeenLastCalledWith("/knowledge-base?q=nginx&type=runbook");
  });

  it("opens the Review queue tab, keeping the filters", async () => {
    query("tag=web");
    mockApi({ who: ADMIN });
    const user = userEvent.setup();
    render(<KbPage />);

    await user.click(await screen.findByRole("tab", { name: /Review queue/ }));
    expect(push).toHaveBeenLastCalledWith("/knowledge-base?view=review&tag=web");
  });

  it("falls back to the entries when an Operator opens the review queue", async () => {
    query("view=review");
    mockApi({ who: OPERATOR });
    render(<KbPage />);

    expect(await screen.findByRole("link", { name: AGENT.title })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Entries" })).toHaveAttribute("aria-selected", "true");
  });

  it("shows the Review queue tab to an Admin who asks for it", async () => {
    query("view=review");
    mockApi({ who: ADMIN });
    render(<KbPage />);

    const tab = await screen.findByRole("tab", { name: /Review queue/ });
    expect(tab).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("loads the next page with Load more", async () => {
    const more = entry("e-3", "Third entry");
    mockApi({
      pages: [
        { items: [AGENT, STALE], has_more: true },
        { items: [more], has_more: false },
      ],
    });
    const user = userEvent.setup();
    render(<KbPage />);

    await user.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByRole("link", { name: more.title })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: AGENT.title })).toBeInTheDocument();
    expect(calls("/kb/entries")).toEqual(["/kb/entries", "/kb/entries?page=2"]);
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  it("shows the error of a failed read", async () => {
    mockApi();
    const answer = vi.mocked(apiFetch).getMockImplementation()!;
    vi.mocked(apiFetch).mockImplementation(async (path, init) => {
      if (path.startsWith("/kb/entries")) throw new ApiError(403, "forbidden");
      return answer(path, init);
    });
    render(<KbPage />);

    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have the rights to do this.");
  });
});
