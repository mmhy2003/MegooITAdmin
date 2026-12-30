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

  it("shows a profile's facts, then says that nobody wrote notes", async () => {
    mockApi({
      ...ENTRY,
      type: "server_profile",
      state: "platform",
      author_type: "platform",
      author_name: "MegooITAdmin",
      body: "",
      facts: {
        lines: [{ label: "OS", value: "Debian GNU/Linux 12" }],
        at: "2026-11-05T10:00:00Z",
        refreshed_at: "2026-11-05T10:00:00Z",
        out_of_date: false,
      },
    });
    const { unmount } = render(<EntryPage entryId="e1" />);

    const facts = await screen.findByRole("heading", { name: "Facts" });
    const notes = screen.getByRole("heading", { name: "Notes" });
    expect(facts.compareDocumentPosition(notes)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(screen.getByText("Debian GNU/Linux 12")).toBeInTheDocument();
    const nobody = screen.getByText(/Nobody has written notes yet\./);
    expect(within(nobody).getByRole("link", { name: "Edit" })).toHaveAttribute("href", "/knowledge-base/e1/edit");
    expect(screen.queryByRole("button", { name: /Verify/ })).toBeNull();
    unmount();

    mockApi({ ...ENTRY, type: "server_profile", body: "", can_manage: false });
    render(<EntryPage entryId="e1" />);
    expect(await screen.findByText(/Nobody has written notes yet\./)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
  });

  it("shows a profile's notes under their heading", async () => {
    mockApi({ ...ENTRY, type: "server_profile" });
    render(<EntryPage entryId="e1" />);

    expect(await screen.findByRole("heading", { name: "Notes" })).toBeInTheDocument();
    expect(screen.getByText("nginx", { selector: "strong" })).toBeInTheDocument();
    expect(screen.queryByText(/Nobody has written notes yet/)).toBeNull();
    expect(screen.queryByRole("heading", { name: "Facts" })).toBeNull();
  });

  it("shows where a resolution worked, its commands and the entries it is promoted from and to", async () => {
    mockApi({
      ...ENTRY,
      worked_count: 1,
      worked: [
        {
          at: "2026-11-05T10:00:00Z",
          version: 3,
          evidence: "The site answers again.",
          server: "web-01",
          group: "staging",
          profile_name: "Ops",
          agent_session_id: "a1",
        },
      ],
      commands: [
        {
          execution_id: "x1",
          server: "web-01",
          command: "systemctl restart nginx",
          exit_status: 0,
          error: null,
          timed_out: false,
          finished_at: "2026-11-05T10:00:00Z",
          linked_version: 3,
          audit_event: 412,
        },
      ],
      promoted_from: { id: "e0", title: "An older fix" },
      promoted_to: { id: "e2", title: "Restart nginx" },
    });
    render(<EntryPage entryId="e1" />);

    const worked = await screen.findByRole("heading", { name: "Worked once" });
    const commands = screen.getByRole("heading", { name: "Commands that ran" });
    const body = screen.getByText("nginx", { selector: "strong" });
    expect(body.compareDocumentPosition(worked)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(worked.compareDocumentPosition(commands)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(screen.getByText("systemctl restart nginx")).toBeInTheDocument();
    const panel = screen.getByRole("complementary", { name: "About this entry" });
    const value = (term: string) => within(panel).getByText(term, { selector: "dt" }).nextElementSibling as HTMLElement;
    expect(within(value("Promoted from")).getByRole("link", { name: "An older fix" })).toHaveAttribute(
      "href",
      "/knowledge-base/e0",
    );
    expect(within(value("Promoted to")).getByRole("link", { name: "Restart nginx" })).toHaveAttribute(
      "href",
      "/knowledge-base/e2",
    );
  });

  it("links a summary to its chat and offers Delete without Edit", async () => {
    const summary: KbEntryDetail = {
      ...ENTRY,
      type: "interaction_summary",
      group_id: null,
      group_name: null,
      state: "platform",
      author_type: "platform",
      author_name: "MegooITAdmin",
      agent_session: { id: "a1", title: "Disk full on web-01", ended_at: "2026-11-05T10:00:00Z" },
    };
    mockApi(summary);
    const { unmount } = render(<EntryPage entryId="e1" />);

    expect(await screen.findByRole("link", { name: "Disk full on web-01" })).toHaveAttribute(
      "href",
      "/assistant?session=a1",
    );
    expect(screen.getByText("Agent session", { selector: "dt" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Edit/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Verify/ })).toBeNull();
    expect(screen.getByRole("button", { name: "More actions" })).toBeInTheDocument();
    unmount();

    mockApi({ ...summary, agent_session: { id: "a1", title: null, ended_at: null } });
    render(<EntryPage entryId="e1" />);
    expect(await screen.findByRole("link", { name: "Untitled" })).toHaveAttribute("href", "/assistant?session=a1");
  });

  it("shows a runbook without any of these parts", async () => {
    mockApi({ ...ENTRY, type: "runbook" });
    render(<EntryPage entryId="e1" />);

    const panel = await screen.findByRole("complementary", { name: "About this entry" });
    expect(within(panel).getAllByRole("term").map((term) => term.textContent)).toEqual([
      "Type",
      "Group",
      "Linked servers",
      "Tags",
      "Written by",
      "Last verified",
      "Version",
    ]);
    expect(screen.getAllByRole("heading").map((heading) => heading.textContent)).toEqual([ENTRY.title]);
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("offers a manager to promote a resolution that worked twice", async () => {
    mockApi({ ...ENTRY, worked_count: 2 });
    render(<EntryPage entryId="e1" />);

    expect(await screen.findByRole("link", { name: "Promote to runbook" })).toHaveAttribute(
      "href",
      "/knowledge-base/new?from=e1",
    );
  });

  it.each<[string, Partial<KbEntryDetail>]>([
    ["that worked once", { worked_count: 1 }],
    ["to a reader", { can_manage: false }],
    ["that has a runbook", { promoted_to: { id: "e2", title: "Restart nginx" } }],
  ])("offers no promotion of a resolution %s", async (_, over) => {
    mockApi({ ...ENTRY, worked_count: 2, ...over });
    render(<EntryPage entryId="e1" />);

    await screen.findByRole("heading", { name: ENTRY.title });
    expect(screen.queryByRole("link", { name: "Promote to runbook" })).toBeNull();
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
