import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Me } from "@/components/profile/profile-page";
import { SecretsPage } from "@/components/secrets/secrets-page";
import { useRefresh } from "@/hooks/use-refresh";
import { switchesFor, type GrantOut, type ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import type { Secret } from "@/lib/secrets";
import type { Server } from "@/lib/servers";
import { DEFAULT_POLICY } from "@/lib/terminal/policy";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");
vi.mock("@/hooks/use-refresh", () => ({ useRefresh: vi.fn() }));

function group(id: string, name: string): ServerGroup {
  return {
    id,
    name,
    description: null,
    created_at: "2026-11-01T00:00:00Z",
    member_count: 1,
    server_count: 1,
    can_manage: true,
    session_policy: DEFAULT_POLICY,
  };
}

const STAGING = group("g-staging", "staging");
const PROD = group("g-prod", "prod");

function grant(g: ServerGroup, manageSecrets: boolean): GrantOut {
  return { group_id: g.id, group_name: g.name, ...switchesFor("admin"), role: "admin", manage_secrets: manageSecrets };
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
const ADMIN = me(null, [grant(STAGING, true), grant(PROD, false)]);
const ADMIN_WITHOUT_SWITCH = me(null, [grant(STAGING, false)]);
const AUDITOR = me("auditor");

function secret(id: string, name: string, extra: Partial<Secret> = {}): Secret {
  return {
    id,
    name,
    group_id: STAGING.id,
    group_name: STAGING.name,
    type: "password",
    description: null,
    env_var: null,
    rotate_by: null,
    value_set_at: "2026-11-01T00:00:00Z",
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-01T00:00:00Z",
    server_ids: [],
    last_used_at: null,
    ...extra,
  };
}

// Today is 2026-12-07 in these tests.
const DB = secret("sec-db", "db-password", {
  type: "database_credential",
  description: "The app's database",
  env_var: "DB_PASSWORD",
  rotate_by: "2026-12-01",
  server_ids: ["s-web", "s-api"],
});
const TOKEN = secret("sec-token", "deploy-token", {
  group_id: null,
  group_name: null,
  type: "api_token",
  rotate_by: "2026-12-10",
  last_used_at: "2026-12-06T10:15:00Z",
});
const KEY = secret("sec-key", "prod-key", {
  group_id: PROD.id,
  group_name: PROD.name,
  type: "ssh_key",
  rotate_by: "2026-12-27",
});

const SERVER = {
  id: "s-web",
  name: "web-01",
  address: "10.0.0.5",
  group_id: STAGING.id,
  group_name: STAGING.name,
} as unknown as Server;

function mockApi({ who = OWNER, secrets = [DB, TOKEN, KEY] }: { who?: Me; secrets?: Secret[] } = {}) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/auth/me") return who;
    if (path === "/secrets") return secrets;
    if (path === "/server-groups") return [STAGING, PROD];
    if (path === "/servers") return [SERVER];
    if (path.startsWith("/secrets/") && path.endsWith("/usage")) return { items: [], has_more: false };
    throw new Error(`unexpected ${path}`);
  });
}

function secretReads() {
  return vi.mocked(apiFetch).mock.calls.filter(([path]) => path === "/secrets");
}

function row(name: string) {
  return within(screen.getByRole("row", { name: new RegExp(name) }));
}

async function choose(user: ReturnType<typeof userEvent.setup>, select: string, option: string) {
  await user.click(screen.getByRole("combobox", { name: select }));
  await user.click(await screen.findByRole("option", { name: option }));
}

async function openMenu(user: ReturnType<typeof userEvent.setup>, name: string, item: string) {
  await user.click(screen.getByRole("button", { name: `Actions for ${name}` }));
  await user.click(await screen.findByRole("menuitem", { name: item }));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 11, 7, 12, 0));
  vi.mocked(apiFetch).mockReset();
  vi.mocked(useRefresh).mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("SecretsPage", () => {
  it("shows the Owner every secret with its group, type, variable, servers, rotation and last use", async () => {
    mockApi();
    render(<SecretsPage />);

    expect(await screen.findByRole("row", { name: /db-password/ })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Secrets" })).toBeInTheDocument();
    const headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers.slice(0, 7)).toEqual([
      "Name",
      "Group",
      "Type",
      "Environment variable",
      "Servers",
      "Rotation",
      "Last used",
    ]);
    expect(row("db-password").getAllByRole("cell").map((c) => c.textContent).slice(0, 5)).toEqual([
      "db-passwordThe app's database",
      "staging",
      "Database credential",
      "DB_PASSWORD",
      "2",
    ]);
    expect(row("deploy-token").getAllByRole("cell").map((c) => c.textContent).slice(1, 5)).toEqual([
      "Platform",
      "API token",
      "—",
      "0",
    ]);
    expect(row("prod-key").getByText("prod")).toBeInTheDocument();
  });

  it("offers the Owner a Platform filter, and the filter narrows the rows", async () => {
    const user = userEvent.setup();
    mockApi();
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });

    await choose(user, "Filter by group", "Platform");
    expect(screen.getByRole("row", { name: /deploy-token/ })).toBeInTheDocument();
    expect(screen.queryByRole("row", { name: /db-password/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("row", { name: /prod-key/ })).not.toBeInTheDocument();

    await choose(user, "Filter by group", "prod");
    expect(screen.getByRole("row", { name: /prod-key/ })).toBeInTheDocument();
    expect(screen.queryByRole("row", { name: /deploy-token/ })).not.toBeInTheDocument();

    await choose(user, "Filter by group", "All groups");
    expect(screen.getAllByRole("row")).toHaveLength(4);
  });

  it("says when the filter leaves no secret", async () => {
    const user = userEvent.setup();
    mockApi({ secrets: [DB] });
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });

    await choose(user, "Filter by group", "prod");
    expect(screen.getByText("No secrets in this group.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("gives an Admin only the groups where they hold Manage secrets, and no Platform", async () => {
    const user = userEvent.setup();
    mockApi({ who: ADMIN, secrets: [DB] });
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });

    await user.click(screen.getByRole("combobox", { name: "Filter by group" }));
    const options = (await screen.findAllByRole("option")).map((o) => o.textContent);
    expect(options).toEqual(["All groups", "staging"]);
    await user.keyboard("{Escape}");

    await user.click(screen.getByRole("button", { name: "New secret" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByRole("heading", { name: "New secret" })).toBeInTheDocument();
    await user.click(dialog.getByRole("combobox", { name: "Group" }));
    expect((await screen.findAllByRole("option")).map((o) => o.textContent)).toEqual(["staging"]);
  });

  it("flags a due rotation, one coming in 3 days, and none 20 days ahead", async () => {
    mockApi();
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });

    expect(row("db-password").getByText("Rotation due")).toBeInTheDocument();
    expect(row("db-password").getByText("1 Dec 2026")).toBeInTheDocument();
    expect(row("deploy-token").getByText("Due in 3 days")).toBeInTheDocument();
    expect(row("prod-key").getByText("27 Dec 2026")).toBeInTheDocument();
    expect(row("prod-key").queryByText(/Due in|Rotation due/)).not.toBeInTheDocument();
  });

  it("says Due in 1 day, and a dash without a rotation date", async () => {
    mockApi({ secrets: [{ ...DB, rotate_by: "2026-12-08" }, { ...KEY, rotate_by: null }] });
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });

    expect(row("db-password").getByText("Due in 1 day")).toBeInTheDocument();
    expect(row("prod-key").getAllByRole("cell")[5]).toHaveTextContent(/^—$/);
  });

  it("shows Never for a secret not used yet, and the time of the last use otherwise", async () => {
    mockApi();
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });

    expect(row("db-password").getAllByRole("cell")[6]).toHaveTextContent(/^Never$/);
    expect(row("deploy-token").getAllByRole("cell")[6]).toHaveTextContent(/6 Dec 2026/);
  });

  it.each([
    ["Edit", "Edit db-password"],
    ["Rotate value", "Rotate the value of db-password"],
    ["Allowed servers", "Servers db-password is allowed on"],
    ["Usage log", "Usage log of db-password"],
    ["Delete", "Delete db-password?"],
  ])("opens the %s dialog from the row menu", async (item, heading) => {
    const user = userEvent.setup();
    mockApi();
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });

    await user.click(screen.getByRole("button", { name: "Actions for db-password" }));
    expect((await screen.findAllByRole("menuitem")).map((m) => m.textContent)).toEqual([
      "Edit",
      "Rotate value",
      "Allowed servers",
      "Usage log",
      "Delete",
    ]);
    await user.click(screen.getByRole("menuitem", { name: item }));
    expect(await screen.findByRole("heading", { name: heading })).toBeInTheDocument();
  });

  it("pauses the background refresh while a dialog is open, and the refresh replaces the secrets", async () => {
    const user = userEvent.setup();
    mockApi();
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });
    expect(vi.mocked(useRefresh).mock.lastCall![1]).toBe(true);

    await openMenu(user, "db-password", "Usage log");
    await screen.findByRole("heading", { name: "Usage log of db-password" });
    expect(vi.mocked(useRefresh).mock.lastCall![1]).toBe(false);

    mockApi({ secrets: [DB] });
    await act(async () => {
      vi.mocked(useRefresh).mock.lastCall![0]();
    });
    expect(vi.mocked(apiFetch)).toHaveBeenLastCalledWith("/secrets", { background: true });
    await waitFor(() => expect(screen.queryByText("deploy-token")).not.toBeInTheDocument());
  });

  it("closes a dialog whose secret is gone, reloads and says so", async () => {
    const user = userEvent.setup();
    mockApi();
    render(<SecretsPage />);
    await screen.findByRole("row", { name: /db-password/ });
    expect(secretReads()).toHaveLength(1);

    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/secrets/sec-db/usage") throw new ApiError(404, "not_found");
      if (path === "/auth/me") return OWNER;
      if (path === "/secrets") return [TOKEN, KEY];
      if (path === "/server-groups") return [STAGING, PROD];
      if (path === "/servers") return [SERVER];
      throw new Error(`unexpected ${path}`);
    });
    await openMenu(user, "db-password", "Usage log");

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await screen.findByRole("alert")).toHaveTextContent("It does not exist, or you cannot see it.");
    await waitFor(() => expect(screen.queryByRole("row", { name: /db-password/ })).not.toBeInTheDocument());
    expect(secretReads()).toHaveLength(2);
  });

  it.each([
    ["an Auditor", AUDITOR],
    ["an Admin without Manage secrets", ADMIN_WITHOUT_SWITCH],
  ])("tells %s who manages secrets, with no table", async (_who, who) => {
    mockApi({ who, secrets: [] });
    render(<SecretsPage />);

    expect(
      await screen.findByText(
        "Secrets are managed by the Owner, and by Admins who hold Manage secrets in a server group. " +
          "Ask the Owner if you need access.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Secrets" })).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New secret" })).not.toBeInTheDocument();
    expect(screen.queryByText("No secrets yet.")).not.toBeInTheDocument();
  });

  it("says there are no secrets yet", async () => {
    mockApi({ secrets: [] });
    render(<SecretsPage />);

    expect(await screen.findByText("No secrets yet.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New secret" })).toBeInTheDocument();
  });
});
