import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import NewEntryRoute from "@/app/(app)/knowledge-base/new/page";
import { EntryEditor } from "@/components/kb/entry-editor";
import type { Me } from "@/components/profile/profile-page";
import { switchesFor, type ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import type { KbEntryDetail, KbSaved } from "@/lib/kb/api";
import type { Server } from "@/lib/servers";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const STAGING = { id: "g-staging", name: "staging", can_manage: true } as ServerGroup;
const PROD = { id: "g-prod", name: "prod", can_manage: false } as ServerGroup;
const WEB = { id: "s-web", name: "web-01", group_id: STAGING.id } as Server;
const DB = { id: "s-db", name: "db-01", group_id: PROD.id } as Server;

function me(platformRole: "owner" | null): Me {
  return {
    user: { id: "u1", name: "Mona", email: "mona@example.com", platform_role: platformRole },
    password_changed_at: "2026-11-01T00:00:00Z",
    totp_confirmed_at: "2026-11-01T00:00:00Z",
    recovery_codes_left: 10,
    grants: [{ group_id: STAGING.id, group_name: STAGING.name, ...switchesFor("admin"), role: "admin" }],
  };
}

const ENTRY: KbEntryDetail = {
  id: "e1",
  group_id: STAGING.id,
  group_name: STAGING.name,
  type: "resolution",
  title: "Nginx restarts after a reload",
  tags: ["nginx"],
  servers: [{ id: WEB.id, name: WEB.name }],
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
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  can_manage: true,
  body: "Reload **nginx** with care.",
  facts: null,
  worked: [],
  commands: [],
  agent_session: null,
  promoted_from: null,
  promoted_to: null,
};

/** A resolution that worked twice, so it can become a runbook. */
const READY: KbEntryDetail = { ...ENTRY, worked_count: 2 };

let push: ReturnType<typeof vi.fn>;

type Answers = { who?: Me; entry?: KbEntryDetail; save?: (body: unknown) => unknown };

function mockApi({ who = me(null), entry = ENTRY, save }: Answers = {}) {
  vi.mocked(apiFetch).mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
    if (path === "/auth/me") return who;
    if (path === "/server-groups") return [STAGING, PROD];
    if (path === "/servers") return [WEB, DB];
    if (path === "/kb/entries/e1" && options?.method === undefined) return entry;
    if (save && (path === "/kb/entries" || path === "/kb/entries/e1")) return save(options?.body);
    throw new Error(`unexpected ${path}`);
  });
}

function saved(over: Partial<KbSaved> = {}): KbSaved {
  return { ...ENTRY, current_version: 2, markers: [], ...over };
}

function saves(): { path: string; method?: string; body?: unknown }[] {
  return vi
    .mocked(apiFetch)
    .mock.calls.filter(([, options]) => options?.method === "POST" || options?.method === "PUT")
    .map(([path, options]) => ({ path, method: options?.method, body: options?.body }));
}

function text(): HTMLTextAreaElement {
  return screen.getByRole("textbox", { name: "Text" }) as HTMLTextAreaElement;
}

async function options(user: ReturnType<typeof userEvent.setup>, select: string): Promise<string[]> {
  await user.click(await screen.findByRole("combobox", { name: select }));
  const names = (await screen.findAllByRole("option")).map((o) => o.textContent ?? "");
  await user.keyboard("{Escape}");
  return names;
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  push = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push, replace: vi.fn(), refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
});

describe("EntryEditor", () => {
  it("shows Type and Group when creating, without Interaction summary, and only the groups the person manages", async () => {
    mockApi();
    const user = userEvent.setup();
    render(<EntryEditor />);

    expect(await options(user, "Type")).toEqual(["Server profile", "Resolution", "Runbook"]);
    expect(await options(user, "Group")).toEqual(["staging"]);
  });

  it("offers an Owner the Platform group, which links no server", async () => {
    mockApi({ who: me("owner") });
    const user = userEvent.setup();
    render(<EntryEditor />);

    expect(await screen.findByRole("combobox", { name: "Linked servers" })).toBeInTheDocument();
    expect(await options(user, "Group")).toEqual(["staging", "Platform"]);
    await user.click(screen.getByRole("combobox", { name: "Group" }));
    await user.click(await screen.findByRole("option", { name: "Platform" }));
    expect(screen.queryByRole("combobox", { name: "Linked servers" })).toBeNull();
  });

  it("hides Type and Group when editing, and loads the entry", async () => {
    mockApi();
    render(<EntryEditor entryId="e1" />);

    expect(await screen.findByDisplayValue(ENTRY.title)).toBeInTheDocument();
    expect(text()).toHaveValue(ENTRY.body);
    expect(screen.queryByRole("combobox", { name: "Type" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Group" })).toBeNull();
    expect(screen.getByRole("button", { name: "Remove server web-01" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Cancel" })).toHaveAttribute("href", "/knowledge-base/e1");
  });

  it("wraps the selection in a server output block whose fence is longer than any backtick run", async () => {
    mockApi();
    const user = userEvent.setup();
    render(<EntryEditor />);

    const box = await screen.findByRole("textbox", { name: "Text" });
    fireEvent.change(box, { target: { value: "Before\nrun ````x```` here\nAfter" } });
    text().setSelectionRange(7, 25);
    await user.click(screen.getByRole("button", { name: "Insert server output" }));
    await user.type(screen.getByRole("textbox", { name: "Label" }), "web-01: nginx -t");
    await user.click(screen.getByRole("button", { name: "Insert" }));

    expect(text()).toHaveValue("Before\n`````evidence web-01: nginx -t\nrun ````x```` here\n`````\nAfter");
    expect(screen.queryByRole("textbox", { name: "Label" })).toBeNull();
  });

  it("draws the preview", async () => {
    mockApi();
    render(<EntryEditor entryId="e1" />);

    const preview = await screen.findByRole("region", { name: "Preview" });
    expect(within(preview).getByText("nginx", { selector: "strong" })).toBeInTheDocument();
  });

  it("creates an entry and opens it with its version and the markers written", async () => {
    mockApi({ save: () => saved({ id: "e9", current_version: 1, markers: ["DB_PASSWORD", "API_TOKEN"] }) });
    const user = userEvent.setup();
    render(<EntryEditor />);

    await user.type(await screen.findByRole("textbox", { name: "Title" }), "Disk fills up");
    await user.type(screen.getByRole("combobox", { name: "Linked servers" }), "web-01{Enter}");
    await user.type(screen.getByRole("textbox", { name: "Tags" }), "disk{Enter}");
    fireEvent.change(text(), { target: { value: "Clean /var/log." } });
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(push).toHaveBeenCalledWith("/knowledge-base/e9?saved=1&marker=DB_PASSWORD&marker=API_TOKEN"),
    );
    expect(saves()).toEqual([
      {
        path: "/kb/entries",
        method: "POST",
        body: {
          group_id: STAGING.id,
          type: "resolution",
          title: "Disk fills up",
          body: "Clean /var/log.",
          tags: ["disk"],
          server_ids: [WEB.id],
        },
      },
    ]);
  });

  it("refuses a server that is not in the group", async () => {
    mockApi();
    const user = userEvent.setup();
    render(<EntryEditor />);

    await user.type(await screen.findByRole("combobox", { name: "Linked servers" }), "db-01{Enter}");
    expect(screen.getByText("No server named db-01 in this group.")).toBeInTheDocument();
  });

  it("changes an entry from its current version and opens it with the new version", async () => {
    mockApi({ save: () => saved() });
    const user = userEvent.setup();
    render(<EntryEditor entryId="e1" />);

    await screen.findByDisplayValue(ENTRY.title);
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/knowledge-base/e1?saved=2"));
    expect(saves()).toEqual([
      {
        path: "/kb/entries/e1",
        method: "PUT",
        body: { title: ENTRY.title, body: ENTRY.body, tags: ["nginx"], server_ids: [WEB.id], base_version: 1 },
      },
    ]);
  });

  it("shows a refused save's places, and Mask them writes the marker over each", async () => {
    const redacted = "token ghp_aaaaaaaaaaaaaaaaaaaa and pass=hunter22 [REDACTED:DB]";
    mockApi({
      save: () => {
        throw new ApiError(422, "invalid", {
          detail: {
            reason: "secret_like",
            title: "Key ghp_bbbbbbbbbbbbbbbbbbbb",
            body: redacted,
            findings: [
              { field: "title", kind: "token", start: 4, end: 28 },
              { field: "body", kind: "token", start: 6, end: 30 },
              { field: "body", kind: "assignment", start: 35, end: 48 },
            ],
          },
        });
      },
    });
    const user = userEvent.setup();
    render(<EntryEditor entryId="e1" />);

    await screen.findByDisplayValue(ENTRY.title);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText("Not saved: 3 places look like secrets. Rewrite them, or mask them."),
    ).toBeInTheDocument();
    expect(text()).toHaveValue(redacted);
    const places = within(screen.getByRole("list", { name: "Secret-like places" })).getAllByRole("listitem");
    expect(places.map((li) => li.textContent)).toEqual([
      "Title: Token, ghp_•••••••• (24 characters)",
      "Text: Token, ghp_•••••••• (24 characters)",
      "Text: Password or key assignment, pas•••••••• (13 characters)",
    ]);

    await user.click(screen.getByRole("button", { name: "Mask them" }));
    expect(screen.getByRole("textbox", { name: "Title" })).toHaveValue("Key [SECRET-LIKE]");
    expect(text()).toHaveValue("token [SECRET-LIKE] and [SECRET-LIKE] [REDACTED:DB]");
    expect(screen.queryByRole("list", { name: "Secret-like places" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Mask them" })).toBeNull();
    expect(push).not.toHaveBeenCalled();
  });

  it("keeps the person's text on a version conflict and links the current version", async () => {
    mockApi({
      save: () => {
        throw new ApiError(409, "version_conflict", { detail: "version_conflict" });
      },
    });
    const user = userEvent.setup();
    render(<EntryEditor entryId="e1" />);

    await screen.findByDisplayValue(ENTRY.title);
    fireEvent.change(text(), { target: { value: "My new text." } });
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText(/This entry changed while you edited it\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the current version" })).toHaveAttribute(
      "href",
      "/knowledge-base/e1",
    );
    expect(text()).toHaveValue("My new text.");
    expect(push).not.toHaveBeenCalled();
  });

  it("links the existing profile when the server already has one", async () => {
    mockApi({
      save: () => {
        throw new ApiError(409, "invalid", { detail: { reason: "profile_exists", entry_id: "e-old" } });
      },
    });
    const user = userEvent.setup();
    render(<EntryEditor />);

    await user.type(await screen.findByRole("textbox", { name: "Title" }), "web-01");
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "Server profile" }));
    await user.type(screen.getByRole("combobox", { name: "Linked servers" }), "web-01{Enter}");
    expect(screen.getByRole("combobox", { name: "Linked servers" })).toBeDisabled();
    fireEvent.change(text(), { target: { value: "A web server." } });
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText(/This server already has a profile\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open it" })).toHaveAttribute("href", "/knowledge-base/e-old");
  });

  it.each([
    ["secret_in_tags", 422, "A tag looks like a secret."],
    ["evidence_unclosed", 422, "A server output block is never closed."],
    ["too_long", 422, "With the markers written in, the title or the text is too long. Shorten it, then save again."],
    ["redaction_unavailable", 503, "The vault could not check this text. Nothing was saved; try again."],
    ["profile_needs_one_server", 422, "profile_needs_one_server"],
  ])("says why a save was refused: %s", async (detail, status, message) => {
    mockApi({
      save: () => {
        throw new ApiError(status, detail, { detail });
      },
    });
    const user = userEvent.setup();
    render(<EntryEditor entryId="e1" />);

    await screen.findByDisplayValue(ENTRY.title);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText(message)).toBeInTheDocument();
  });
});

describe("EntryEditor, promoting a resolution", () => {
  it("opens a new runbook filled from the resolution", async () => {
    mockApi({ entry: READY });
    render(<EntryEditor promoteFrom="e1" />);

    expect(await screen.findByRole("textbox", { name: "Title" })).toHaveValue(READY.title);
    expect(screen.getByRole("heading", { name: "New entry" })).toBeInTheDocument();
    expect(text()).toHaveValue(READY.body);
    expect(screen.getByRole("combobox", { name: "Group" })).toHaveTextContent("staging");
    expect(screen.getByRole("button", { name: "Remove server web-01" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove tag nginx" })).toBeInTheDocument();
    const source = screen.getByRole("link", { name: READY.title });
    expect(source).toHaveAttribute("href", "/knowledge-base/e1");
    expect(source.parentElement).toHaveTextContent(
      `A new runbook from the resolution ${READY.title}. The resolution stays as it is.`,
    );
    expect(screen.getByRole("link", { name: "Cancel" })).toHaveAttribute("href", "/knowledge-base/e1");
  });

  it("keeps the type a runbook", async () => {
    mockApi({ entry: READY });
    render(<EntryEditor promoteFrom="e1" />);

    const type = await screen.findByRole("combobox", { name: "Type" });
    expect(type).toHaveTextContent("Runbook");
    expect(type).toBeDisabled();
  });

  it("fills in a platform resolution for an Owner, without servers", async () => {
    mockApi({ who: me("owner"), entry: { ...READY, group_id: null, group_name: null, servers: [] } });
    render(<EntryEditor promoteFrom="e1" />);

    expect(await screen.findByRole("combobox", { name: "Group" })).toHaveTextContent("Platform");
    expect(screen.queryByRole("combobox", { name: "Linked servers" })).toBeNull();
  });

  it("creates the runbook from the resolution and opens it", async () => {
    mockApi({ entry: READY, save: () => saved({ id: "e9", type: "runbook", current_version: 1 }) });
    const user = userEvent.setup();
    render(<EntryEditor promoteFrom="e1" />);

    const title = await screen.findByRole("textbox", { name: "Title" });
    fireEvent.change(title, { target: { value: "Restart nginx" } });
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/knowledge-base/e9?saved=1"));
    expect(saves()).toEqual([
      {
        path: "/kb/entries",
        method: "POST",
        body: {
          group_id: STAGING.id,
          type: "runbook",
          title: "Restart nginx",
          body: READY.body,
          tags: ["nginx"],
          server_ids: [WEB.id],
          promoted_from: "e1",
        },
      },
    ]);
  });

  it.each([
    ["already_promoted", 409, "This resolution already has a runbook."],
    ["not_ready_to_promote", 409, "This resolution has not worked twice yet."],
    ["not_a_resolution", 422, "Only a resolution can be promoted."],
  ])("says why the runbook was refused: %s", async (detail, status, message) => {
    mockApi({
      entry: READY,
      save: () => {
        throw new ApiError(status, detail, { detail });
      },
    });
    const user = userEvent.setup();
    render(<EntryEditor promoteFrom="e1" />);

    await user.click(await screen.findByRole("button", { name: "Save" }));

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(text()).toHaveValue(READY.body);
    expect(push).not.toHaveBeenCalled();
  });

  it.each<[string, Partial<KbEntryDetail>, string]>([
    ["worked once", { worked_count: 1 }, "This resolution has not worked twice yet."],
    ["has a runbook", { promoted_to: { id: "e2", title: "Fix" } }, "This resolution already has a runbook."],
    ["is a runbook", { type: "runbook" }, "Only a resolution can be promoted."],
    ["the person does not manage", { can_manage: false }, "You do not have the rights to do this."],
  ])("shows no form for an entry that %s", async (_, over, message) => {
    mockApi({ entry: { ...READY, ...over } });
    render(<EntryEditor promoteFrom="e1" />);

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the entry" })).toHaveAttribute("href", "/knowledge-base/e1");
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("is opened by the address of a new entry when it names one resolution", async () => {
    mockApi({ entry: READY });
    const open = async (query: { from?: string | string[] }) =>
      render(await NewEntryRoute({ searchParams: Promise.resolve(query) }));

    const { unmount } = await open({ from: "e1" });
    expect(await screen.findByRole("textbox", { name: "Title" })).toHaveValue(READY.title);
    unmount();

    for (const query of [{}, { from: ["e1", "e2"] }]) {
      const plain = await open(query);
      expect(await screen.findByRole("textbox", { name: "Title" })).toHaveValue("");
      expect(screen.getByRole("combobox", { name: "Type" })).toBeEnabled();
      plain.unmount();
    }
  });
});
