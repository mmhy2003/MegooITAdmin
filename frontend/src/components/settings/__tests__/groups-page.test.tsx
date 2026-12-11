import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { GroupsPage } from "@/components/settings/groups-page";
import { apiFetch } from "@/lib/api";
import { type ServerGroup, switchesFor, type UserRow } from "@/lib/access";
import { DEFAULT_POLICY } from "@/lib/terminal/policy";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const PRODUCTION: ServerGroup = {
  id: "g-production",
  name: "production",
  description: "Live servers",
  created_at: "2026-11-01T00:00:00Z",
  member_count: 0,
  server_count: 5,
  can_manage: true,
  session_policy: {
    require_reason: true,
    require_second_factor: true,
    hours: { days: [1, 2, 3, 4, 5], from: "08:00", to: "18:00", time_zone: "Africa/Cairo" },
    idle_minutes: 15,
    recording_days: 90,
    file_transfer: false,
    desktop_clipboard: false,
    desktop_drive: false,
  },
};
const STAGING: ServerGroup = {
  id: "g-staging",
  name: "staging",
  description: null,
  created_at: "2026-11-01T00:00:00Z",
  member_count: 2,
  server_count: 0,
  can_manage: true,
  session_policy: DEFAULT_POLICY,
};

function person(id: string, name: string, groups: string[]): UserRow {
  return {
    id,
    name,
    email: `${id}@example.com`,
    platform_role: null,
    status: "active",
    mfa_enrolled: true,
    invite_expires_at: null,
    grants: groups.map((g) => ({ group_id: g, group_name: g, role: "admin", ...switchesFor("admin") })),
  };
}

const USERS: UserRow[] = [
  person("u-ada", "Ada Admin", ["g-staging"]),
  person("u-otto", "Otto Operator", ["g-production", "g-staging"]),
  { ...person("u-olive", "Olive Owner", []), platform_role: "owner" },
];

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
    if (path === "/server-groups" && init?.method === "POST") return STAGING;
    if (path.startsWith("/server-groups/") && init?.method === "PATCH") return STAGING;
    if (path.startsWith("/server-groups/") && init?.method === "DELETE") return undefined;
    if (path === "/server-groups") return [PRODUCTION, STAGING];
    if (path === "/users") return USERS;
    throw new Error(`unexpected ${path}`);
  });
}

function listCalls() {
  return vi.mocked(apiFetch).mock.calls.filter(([path, init]) => path === "/server-groups" && !init).length;
}

describe("GroupsPage", () => {
  it("lists each group with its description, how many people hold a role in it and how many servers it holds", async () => {
    mockApi();
    render(<GroupsPage />);

    expect(await screen.findByRole("heading", { name: "Server groups" })).toBeInTheDocument();
    const headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers.slice(0, 5)).toEqual(["Name", "Description", "People", "Servers", "Remote access"]);
    const staging = within(await screen.findByRole("row", { name: /staging/ }));
    expect(staging.getAllByRole("cell").map((c) => c.textContent).slice(2, 4)).toEqual(["2", "0"]);
    expect(staging.getByRole("button", { name: "Edit staging" })).toBeInTheDocument();
    expect(staging.getByRole("button", { name: "Delete staging" })).toBeInTheDocument();
    const production = within(screen.getByRole("row", { name: /production/ }));
    expect(production.getByText("Live servers")).toBeInTheDocument();
    expect(production.getAllByRole("cell").map((c) => c.textContent).slice(2, 4)).toEqual(["0", "5"]);
  });

  it("sums up each group's remote access policy", async () => {
    const idle = { ...STAGING, id: "g-lab", name: "lab", session_policy: { ...DEFAULT_POLICY, idle_minutes: 30 } };
    const kept = {
      ...STAGING,
      id: "g-vault",
      name: "vault",
      session_policy: { ...DEFAULT_POLICY, recording_days: 30 },
    };
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups") return [PRODUCTION, STAGING, idle, kept];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);

    const cell = async (name: RegExp) => within(await screen.findByRole("row", { name })).getAllByRole("cell")[4];
    expect(await cell(/production/)).toHaveTextContent("Reason · Code · Mon–Fri 08:00–18:00 · idle 15 min");
    expect(await cell(/staging/)).toHaveTextContent(/^None$/);
    expect(await cell(/lab/)).toHaveTextContent(/^idle 30 min$/);
    expect(await cell(/vault/)).toHaveTextContent(/^recordings 30 days · idle 15 min$/);
  });

  it("shows file transfer in a group's policy", async () => {
    const files = { ...STAGING, session_policy: { ...DEFAULT_POLICY, file_transfer: true } };
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups") return [files];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);

    const row = within(await screen.findByRole("row", { name: /staging/ }));
    expect(row.getAllByRole("cell")[4]).toHaveTextContent(/^file transfer · idle 15 min$/);
  });

  it("shows the clipboard and the shared drive in a group's policy, beside file transfer", async () => {
    const desktops = {
      ...STAGING,
      session_policy: { ...DEFAULT_POLICY, file_transfer: true, desktop_clipboard: true, desktop_drive: true },
    };
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups") return [desktops];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);

    const row = within(await screen.findByRole("row", { name: /staging/ }));
    expect(row.getAllByRole("cell")[4]).toHaveTextContent(
      /^file transfer · clipboard · shared drive · idle 15 min$/,
    );
  });

  it("shows the shared drive alone when only it is on", async () => {
    const drive = { ...STAGING, session_policy: { ...DEFAULT_POLICY, desktop_drive: true } };
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups") return [drive];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);

    const row = within(await screen.findByRole("row", { name: /staging/ }));
    expect(row.getAllByRole("cell")[4]).toHaveTextContent(/^shared drive · idle 15 min$/);
  });

  it("sets a group's remote access from its button and puts the saved group in its row", async () => {
    const saved = { ...STAGING, session_policy: { ...DEFAULT_POLICY, require_reason: true } };
    vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
      if (path === "/server-groups/g-staging/session-policy" && init?.method === "PUT") return saved;
      if (path === "/server-groups") return [PRODUCTION, STAGING];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);
    const user = userEvent.setup();

    const production = within(await screen.findByRole("row", { name: /production/ }));
    expect(production.getByRole("button", { name: "Remote access of production" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remote access of staging" }));
    expect(screen.getByRole("heading", { name: "Remote access of staging" })).toBeInTheDocument();
    await user.click(screen.getByRole("switch", { name: "Require a reason" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const staging = within(screen.getByRole("row", { name: /staging/ }));
    expect(staging.getAllByRole("cell")[4]).toHaveTextContent("Reason · idle 15 min");
    expect(listCalls()).toBe(1);
  });

  it("creates a group from New group and reloads", async () => {
    mockApi();
    render(<GroupsPage />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "New group" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "staging");
    await user.click(screen.getByRole("button", { name: "Create group" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups", {
      method: "POST",
      body: { name: "staging", description: "" },
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(listCalls()).toBe(2);
  });

  it("edits a group from its Edit button", async () => {
    mockApi();
    render(<GroupsPage />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Edit production" }));
    expect(screen.getByRole("heading", { name: "Edit production" })).toBeInTheDocument();
    await user.clear(screen.getByRole("textbox", { name: "Description" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-production", {
      method: "PATCH",
      body: { name: "production", description: "" },
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(listCalls()).toBe(2);
  });

  it("opens the log file patterns of a group from its Log files button", async () => {
    mockApi();
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups/g-staging/log-allowlist") return { can_manage: true, patterns: [] };
      if (path === "/server-groups") return [PRODUCTION, STAGING];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);
    const user = userEvent.setup();

    const production = within(await screen.findByRole("row", { name: /production/ }));
    expect(production.getByRole("button", { name: "Log files of production" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Log files of staging" }));

    expect(screen.getByRole("heading", { name: "Log file patterns of staging" })).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-staging/log-allowlist");
  });

  it("opens the protected process names of a group from its Lock button", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups/g-staging/protected-processes") return { can_manage: true, names: [] };
      if (path === "/server-groups") return [PRODUCTION, STAGING];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);
    const user = userEvent.setup();

    const production = within(await screen.findByRole("row", { name: /production/ }));
    expect(production.getByRole("button", { name: "Protected processes of production" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Protected processes of staging" }));

    expect(screen.getByRole("heading", { name: "Protected names of staging" })).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-staging/protected-processes");
  });

  it("opens a group's Approvals from its button, warning when only the Owner may approve", async () => {
    const lab = { ...STAGING, id: "g-lab", name: "lab", member_count: 0 };
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups/g-lab/approval-policy") {
        return { destructive_approval: "two_approvers", own_session_approvals: true };
      }
      if (path === "/server-groups") return [PRODUCTION, lab];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);
    const user = userEvent.setup();

    const production = within(await screen.findByRole("row", { name: /production/ }));
    expect(production.getByRole("button", { name: "Approvals of production" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Approvals of lab" }));

    expect(screen.getByRole("heading", { name: "Approvals of lab" })).toBeInTheDocument();
    expect(await screen.findByRole("radio", { name: "Two approvers" })).toBeChecked();
    expect(screen.getByText(/Only one person may approve here/)).toBeInTheDocument();
  });

  it("counts a group's Admins and the Owner as the people who may approve", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups/g-production/approval-policy") {
        return { destructive_approval: "two_approvers", own_session_approvals: true };
      }
      if (path === "/server-groups") return [PRODUCTION, STAGING];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Approvals of production" }));

    expect(await screen.findByRole("radio", { name: "Two approvers" })).toBeChecked();
    expect(screen.queryByText(/Only one person may approve here/)).not.toBeInTheDocument();
  });

  it("shows no Approvals button to an Admin, who is not told who holds a role in a group", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups") return [{ ...STAGING, member_count: null }];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);

    const staging = within(await screen.findByRole("row", { name: /staging/ }));
    expect(staging.getByRole("button", { name: "Remote access of staging" })).toBeInTheDocument();
    expect(staging.queryByRole("button", { name: "Approvals of staging" })).not.toBeInTheDocument();
    expect(staging.queryByRole("button", { name: "Agent profiles of staging" })).not.toBeInTheDocument();
  });

  it("opens a group's agent profiles from its button, after Approvals", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups/g-production/agent-profiles") {
        return { rule: "listed", profiles: [{ id: "p-local", name: "Local", model: "ollama/qwen3", allowed: true }] };
      }
      if (path === "/server-groups") return [PRODUCTION, STAGING];
      if (path === "/users") return USERS;
      throw new Error(`unexpected ${path}`);
    });
    render(<GroupsPage />);
    const user = userEvent.setup();

    const production = within(await screen.findByRole("row", { name: /production/ }));
    const buttons = production.getAllByRole("button").map((b) => b.getAttribute("aria-label"));
    expect(buttons.indexOf("Agent profiles of production")).toBe(buttons.indexOf("Approvals of production") + 1);
    await user.click(production.getByRole("button", { name: "Agent profiles of production" }));

    expect(screen.getByRole("heading", { name: "Agent profiles of production" })).toBeInTheDocument();
    expect(await screen.findByRole("radio", { name: "Only these" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Local/ })).toBeChecked();
  });

  it("names the people who hold a role in a group before deleting it", async () => {
    mockApi();
    render(<GroupsPage />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Delete staging" }));
    expect(screen.getByText("These people lose their role in it: Ada Admin, Otto Operator.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete group" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-staging", { method: "DELETE" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(listCalls()).toBe(2);
  });
});
