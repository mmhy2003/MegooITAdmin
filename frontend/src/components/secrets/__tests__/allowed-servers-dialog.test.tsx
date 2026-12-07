import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AllowedServersDialog } from "@/components/secrets/allowed-servers-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { Secret } from "@/lib/secrets";
import type { Server } from "@/lib/servers";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const WEB: Server = {
  id: "s-web",
  name: "web-01",
  address: "10.0.0.5",
  port: 22,
  os: "linux",
  role: "web",
  tags: [],
  group_id: "g-staging",
  group_name: "staging",
  connection_settings: { username: "megoo", terminal_accounts: [] },
  host_key: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  can_manage: true,
  host_key_state: "not_pinned",
  host_key_fingerprint: null,
  host_key_type: null,
  host_key_pinned_at: null,
  host_key_changed_at: null,
  host_key_offered: null,
  can_connect: true,
  can_view_logs: false,
  can_view_processes: false,
  can_manage_processes: false,
  can_manage_services: false,
  metrics_interval_seconds: 5,
  monitoring: null,
  desktop_protocol: null,
  desktop_account_count: 0,
  can_connect_desktop: false,
  certificate: null,
};
const DB: Server = { ...WEB, id: "s-db", name: "db-01", address: "db.internal" };
const PROD: Server = {
  ...WEB,
  id: "s-prod",
  name: "api-01",
  address: "10.9.0.1",
  group_id: "g-prod",
  group_name: "prod",
};
const SERVERS = [WEB, DB, PROD];

const SECRET: Secret = {
  id: "sec-1",
  name: "db-password",
  group_id: "g-staging",
  group_name: "staging",
  type: "database_credential",
  description: null,
  env_var: "DB_PASSWORD",
  rotate_by: null,
  value_set_at: "2026-11-01T00:00:00Z",
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  server_ids: ["s-web"],
  last_used_at: null,
};

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(SECRET);
});

function renderDialog(secret: Secret = SECRET) {
  const onSaved = vi.fn();
  const onGone = vi.fn();
  render(
    <AllowedServersDialog
      secret={secret}
      servers={SERVERS}
      open
      onOpenChange={vi.fn()}
      onSaved={onSaved}
      onGone={onGone}
    />,
  );
  return { onSaved, onGone, user: userEvent.setup() };
}

describe("AllowedServersDialog", () => {
  it("ticks the servers the secret is allowed on", () => {
    renderDialog();

    expect(screen.getByRole("heading", { name: "Servers db-password is allowed on" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "web-01" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "db-01" })).not.toBeChecked();
    expect(screen.queryByRole("checkbox", { name: "api-01" })).not.toBeInTheDocument();
  });

  it("sends the new set", async () => {
    const { user, onSaved } = renderDialog();

    await user.click(screen.getByRole("checkbox", { name: "web-01" }));
    await user.click(screen.getByRole("checkbox", { name: "db-01" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(apiFetch).toHaveBeenCalledWith("/secrets/sec-1/servers", {
      method: "PUT",
      body: { server_ids: ["s-db"] },
    });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("sends nothing for an unchanged set and says so", async () => {
    const { user, onSaved } = renderDialog({ ...SECRET, server_ids: ["s-web", "s-db"] });

    // Untick and tick again: the same set in another order.
    await user.click(screen.getByRole("checkbox", { name: "web-01" }));
    await user.click(screen.getByRole("checkbox", { name: "web-01" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Nothing has changed.")).toBeInTheDocument();
    expect(apiFetch).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("lists the servers of every group for a platform secret", () => {
    renderDialog({ ...SECRET, group_id: null, group_name: null, server_ids: ["s-prod"] });

    expect(screen.getByRole("group", { name: "staging" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "prod" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "api-01" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "web-01" })).not.toBeChecked();
  });

  it("says a group secret goes only on its group's servers", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(422, "server_not_in_group"));
    const { user, onSaved } = renderDialog();

    await user.click(screen.getByRole("checkbox", { name: "db-01" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText("A group secret can be allowed only on servers of its group."),
    ).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("says a server was removed meanwhile", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(422, "unknown_server"));
    const { user } = renderDialog();

    await user.click(screen.getByRole("checkbox", { name: "db-01" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("A server was removed meanwhile. The list has been reloaded.")).toBeInTheDocument();
  });

  it("calls onGone when the secret no longer exists", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    const { user, onGone, onSaved } = renderDialog();

    await user.click(screen.getByRole("checkbox", { name: "db-01" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(onGone).toHaveBeenCalledTimes(1);
    expect(onSaved).not.toHaveBeenCalled();
  });
});
