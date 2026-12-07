import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ServerChecklist } from "@/components/secrets/server-checklist";
import type { Server } from "@/lib/servers";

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

function renderList(props: Partial<Parameters<typeof ServerChecklist>[0]> = {}) {
  const onChange = vi.fn();
  render(<ServerChecklist servers={SERVERS} groupId="g-staging" selected={[]} onChange={onChange} {...props} />);
  return { onChange, user: userEvent.setup() };
}

describe("ServerChecklist", () => {
  it("shows only the servers of the group, each with its address", () => {
    renderList();

    expect(screen.getByRole("checkbox", { name: "web-01" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "db-01" })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "api-01" })).not.toBeInTheDocument();
    expect(screen.getByText("10.0.0.5")).toBeInTheDocument();
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  });

  it("filters by name or address, whatever the case", async () => {
    const { user } = renderList();

    await user.type(screen.getByRole("textbox", { name: "Filter servers" }), "DB.INT");
    expect(screen.getByRole("checkbox", { name: "db-01" })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "web-01" })).not.toBeInTheDocument();

    await user.clear(screen.getByRole("textbox", { name: "Filter servers" }));
    await user.type(screen.getByRole("textbox", { name: "Filter servers" }), "WEB");
    expect(screen.getByRole("checkbox", { name: "web-01" })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "db-01" })).not.toBeInTheDocument();
  });

  it("groups every server under its group's name for a platform secret", () => {
    renderList({ groupId: null });

    const headings = screen.getAllByRole("heading").map((h) => h.textContent);
    expect(headings).toEqual(["prod", "staging"]);
    const prod = screen.getByRole("group", { name: "prod" });
    expect(within(prod).getByRole("checkbox", { name: "api-01" })).toBeInTheDocument();
    expect(within(prod).queryByRole("checkbox", { name: "web-01" })).not.toBeInTheDocument();
    const staging = screen.getByRole("group", { name: "staging" });
    expect(within(staging).getByRole("checkbox", { name: "web-01" })).toBeInTheDocument();
  });

  it("reports the ids ticked and unticked", async () => {
    const { onChange, user } = renderList({ selected: ["s-web"] });

    expect(screen.getByRole("checkbox", { name: "web-01" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "db-01" })).not.toBeChecked();

    await user.click(screen.getByRole("checkbox", { name: "db-01" }));
    expect(onChange).toHaveBeenLastCalledWith(["s-web", "s-db"]);

    await user.click(screen.getByRole("checkbox", { name: "web-01" }));
    expect(onChange).toHaveBeenLastCalledWith([]);
  });

  it("says when the group has no servers", () => {
    renderList({ groupId: "g-empty" });
    expect(screen.getByText("No servers in this group yet.")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });
});
