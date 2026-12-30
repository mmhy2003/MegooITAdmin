import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EntryPage } from "@/components/kb/entry-page";
import { ApiError, apiFetch } from "@/lib/api";
import type { KbEntryDetail, KbVersion } from "@/lib/kb/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));

const ENTRY: KbEntryDetail = {
  id: "e1",
  group_id: "g-staging",
  group_name: "staging",
  type: "resolution",
  title: "Nginx restarts after a reload",
  tags: ["nginx", "reload"],
  servers: [
    { id: "s-web", name: "web-01" },
    { id: null, name: "web-old" },
  ],
  state: "unreviewed",
  stale: false,
  facts_out_of_date: false,
  worked_count: 0,
  last_verified: { at: "2026-11-05T10:00:00Z", by_name: "Grace", version: 2 },
  current_version: 3,
  author_type: "agent",
  author_name: "Claude Code session",
  redacted: 0,
  masked: 0,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-06T00:00:00Z",
  can_manage: true,
  body: "Reload **nginx** with care.",
  facts: null,
  worked: [],
  commands: [],
  agent_session: null,
  promoted_from: null,
  promoted_to: null,
};

const VERSIONS: KbVersion[] = [
  {
    number: 1,
    title: ENTRY.title,
    tags: [],
    servers: [],
    author_type: "human",
    author_name: "Ada",
    created_at: "2026-11-01T00:00:00Z",
    redacted: 0,
    masked: 0,
    restored_from: null,
    verified_at: "2026-11-01T00:00:00Z",
    verified_by_name: "Ada",
  },
];

let push: ReturnType<typeof vi.fn>;
let replace: ReturnType<typeof vi.fn>;

function mockApi(entry: KbEntryDetail = ENTRY, verify: () => unknown = () => ({ ...entry, state: "verified" })) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/kb/entries/e1") return entry;
    if (path === "/kb/entries/e1/versions") return VERSIONS;
    if (path === "/kb/entries/e1/verify") return verify();
    throw new Error(`unexpected ${path}`);
  });
}

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

function calls(path: string): number {
  return vi.mocked(apiFetch).mock.calls.filter(([p]) => p === path).length;
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  push = vi.fn();
  replace = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push, replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  query("");
});

describe("EntryPage", () => {
  it("shows the title, the state and the body", async () => {
    mockApi();
    render(<EntryPage entryId="e1" />);

    expect(await screen.findByRole("heading", { name: ENTRY.title })).toBeInTheDocument();
    expect(screen.getByText("UNREVIEWED")).toBeInTheDocument();
    expect(screen.getByText("nginx", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Read" })).toHaveAttribute("aria-selected", "true");
  });

  it("says the version a save wrote and the markers it wrote, as the editor asked", async () => {
    mockApi();
    query("saved=3&marker=DB_PASSWORD&marker=API_TOKEN");
    render(<EntryPage entryId="e1" />);

    expect(await screen.findByText("Saved as version 3")).toBeInTheDocument();
    expect(screen.getByText("Replaced with markers: DB_PASSWORD, API_TOKEN")).toBeInTheDocument();
  });

  it("says nothing of a save when it was not opened by one", async () => {
    mockApi();
    query("saved=3");
    const { unmount } = render(<EntryPage entryId="e1" />);
    expect(await screen.findByText("Saved as version 3")).toBeInTheDocument();
    expect(screen.queryByText(/Replaced with markers/)).toBeNull();
    unmount();

    query("");
    render(<EntryPage entryId="e1" />);
    await screen.findByRole("heading", { name: ENTRY.title });
    expect(screen.queryByText(/Saved as version/)).toBeNull();
  });

  it("shows a summary without a group, written by the platform", async () => {
    mockApi({
      ...ENTRY,
      type: "interaction_summary",
      group_id: null,
      group_name: null,
      state: "platform",
      author_type: "platform",
      author_name: "MegooITAdmin",
    });
    render(<EntryPage entryId="e1" />);

    const panel = await screen.findByRole("complementary", { name: "About this entry" });
    const value = (term: string) => within(panel).getByText(term, { selector: "dt" }).nextElementSibling!;
    expect(value("Group")).toHaveTextContent("—");
    expect(value("Written by")).toHaveTextContent("PLATFORMMegooITAdmin");
  });

  it("shows the side panel's values", async () => {
    mockApi();
    render(<EntryPage entryId="e1" />);

    const panel = await screen.findByRole("complementary", { name: "About this entry" });
    const value = (term: string) => within(panel).getByText(term, { selector: "dt" }).nextElementSibling!;
    expect(value("Type")).toHaveTextContent("Resolution");
    expect(value("Group")).toHaveTextContent("staging");
    expect(within(value("Linked servers") as HTMLElement).getByRole("link", { name: "web-01" })).toHaveAttribute(
      "href",
      "/servers/s-web",
    );
    expect(within(value("Linked servers") as HTMLElement).queryByRole("link", { name: "web-old" })).toBeNull();
    expect(value("Linked servers")).toHaveTextContent("web-old");
    expect(value("Tags")).toHaveTextContent("nginxreload");
    expect(value("Written by")).toHaveTextContent("AIClaude Code session");
    expect(value("Last verified")).toHaveTextContent("5 Nov 2026 by Grace, version 2");
    expect(value("Version")).toHaveTextContent("3");
  });

  it("names a platform entry's group Platform and an entry never verified", async () => {
    mockApi({ ...ENTRY, group_id: null, group_name: null, servers: [], tags: [], last_verified: null });
    render(<EntryPage entryId="e1" />);

    const panel = await screen.findByRole("complementary", { name: "About this entry" });
    const value = (term: string) => within(panel).getByText(term, { selector: "dt" }).nextElementSibling!;
    expect(value("Group")).toHaveTextContent("Platform");
    expect(value("Linked servers")).toHaveTextContent("None");
    expect(value("Last verified")).toHaveTextContent("Never");
  });

  it("offers an Admin Edit, Verify on an unreviewed entry and Delete in a menu", async () => {
    mockApi();
    const user = userEvent.setup();
    render(<EntryPage entryId="e1" />);

    expect(await screen.findByRole("link", { name: /Edit/ })).toHaveAttribute("href", "/knowledge-base/e1/edit");
    expect(screen.getByRole("button", { name: /Verify/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: /Delete/ }));
    expect(
      await screen.findByRole("heading", { name: `Delete "${ENTRY.title}" and its 3 versions for good?` }),
    ).toBeInTheDocument();
  });

  it("offers no Verify on a verified entry", async () => {
    mockApi({ ...ENTRY, state: "verified" });
    render(<EntryPage entryId="e1" />);

    expect(await screen.findByRole("link", { name: /Edit/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Verify/ })).not.toBeInTheDocument();
  });

  it("offers an Operator none of the actions", async () => {
    mockApi({ ...ENTRY, can_manage: false });
    render(<EntryPage entryId="e1" />);

    await screen.findByRole("heading", { name: ENTRY.title });
    expect(screen.queryByRole("link", { name: /Edit/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Verify/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More actions" })).not.toBeInTheDocument();
  });

  it("verifies the current version, then reads the entry again", async () => {
    mockApi();
    const user = userEvent.setup();
    render(<EntryPage entryId="e1" />);

    await user.click(await screen.findByRole("button", { name: /Verify/ }));

    expect(apiFetch).toHaveBeenCalledWith("/kb/entries/e1/verify", { method: "POST", body: { version: 3 } });
    await vi.waitFor(() => expect(calls("/kb/entries/e1")).toBe(2));
  });

  it("says when the entry changed before it was verified", async () => {
    mockApi(ENTRY, () => {
      throw new ApiError(409, "version_conflict");
    });
    const user = userEvent.setup();
    render(<EntryPage entryId="e1" />);

    await user.click(await screen.findByRole("button", { name: /Verify/ }));

    expect(await screen.findByText("This entry changed. Reload to see the new version.")).toBeInTheDocument();
  });

  it("goes back to the knowledge base after a delete", async () => {
    mockApi();
    vi.mocked(apiFetch).mockImplementation(async (path: string) => (path === "/kb/entries/e1" ? ENTRY : undefined));
    const user = userEvent.setup();
    render(<EntryPage entryId="e1" />);

    await user.click(await screen.findByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: /Delete/ }));
    await user.click(await screen.findByRole("button", { name: "Delete" }));

    expect(apiFetch).toHaveBeenCalledWith("/kb/entries/e1", { method: "DELETE" });
    expect(push).toHaveBeenCalledWith("/knowledge-base");
  });

  it("says an entry that is missing does not exist", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    render(<EntryPage entryId="e1" />);

    expect(await screen.findByText("This entry does not exist, or you cannot see it.")).toBeInTheDocument();
  });

  it("opens History from the address and puts the tab in the address", async () => {
    mockApi();
    query("tab=history");
    const user = userEvent.setup();
    render(<EntryPage entryId="e1" />);

    expect(await screen.findByRole("listitem", { name: "Version 1" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "History" })).toHaveAttribute("aria-selected", "true");
    await user.click(screen.getByRole("tab", { name: "Read" }));
    expect(replace).toHaveBeenCalledWith("/knowledge-base/e1", { scroll: false });
    expect(screen.queryByRole("listitem", { name: "Version 1" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "History" }));
    expect(replace).toHaveBeenCalledWith("/knowledge-base/e1?tab=history", { scroll: false });
  });
});
