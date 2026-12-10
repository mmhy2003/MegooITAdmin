import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ServerDialog } from "@/components/servers/server-dialog";
import type { ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import type { Server } from "@/lib/servers";
import { DEFAULT_POLICY } from "@/lib/terminal/policy";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

function group(id: string, name: string): ServerGroup {
  return {
    id,
    name,
    description: null,
    created_at: "2026-11-01T00:00:00Z",
    member_count: 1,
    server_count: 0,
    can_manage: true,
    session_policy: DEFAULT_POLICY,
  };
}

const GROUPS = [group("g-production", "production"), group("g-staging", "staging")];

const WEB: Server = {
  id: "s-1",
  name: "web-01",
  address: "10.0.0.5",
  port: 22,
  os: "linux",
  role: "web",
  tags: ["nginx"],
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

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function renderDialog(props: Partial<Parameters<typeof ServerDialog>[0]> = {}) {
  const onSaved = vi.fn();
  const onStale = vi.fn();
  render(
    <ServerDialog
      server={null}
      groups={GROUPS}
      defaultGroupId="g-staging"
      tags={["db", "web"]}
      open
      onOpenChange={vi.fn()}
      onSaved={onSaved}
      onStale={onStale}
      {...props}
    />,
  );
  return { onSaved, onStale, user: userEvent.setup() };
}

describe("ServerDialog", () => {
  it("registers a server with the defaults", async () => {
    const saved = { ...WEB, id: "s-2" };
    vi.mocked(apiFetch).mockResolvedValue(saved);
    const { user, onSaved } = renderDialog();

    expect(screen.getByRole("heading", { name: "Register a server" })).toBeInTheDocument();
    await user.type(screen.getByLabelText("Name"), "web-02");
    await user.type(screen.getByLabelText("Address"), "10.0.0.6");
    await user.type(screen.getByLabelText("Tags"), "web{Enter}");
    await user.click(screen.getByRole("button", { name: "Register server" }));

    expect(apiFetch).toHaveBeenCalledWith("/servers", {
      method: "POST",
      body: {
        name: "web-02",
        address: "10.0.0.6",
        group_id: "g-staging",
        os: "linux",
        port: 22,
        metrics_interval_seconds: 5,
        role: null,
        tags: ["web"],
        connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: null, command_account: null },
      },
    });
    expect(onSaved).toHaveBeenCalledWith(saved);
  });

  it("starts in the first group without a default one", () => {
    renderDialog({ defaultGroupId: null });
    expect(screen.getByRole("combobox", { name: "Server group" })).toHaveTextContent("production");
  });

  it("follows the operating system with the port until the port is edited", async () => {
    const { user } = renderDialog();
    const port = screen.getByLabelText("Port");

    expect(port).toHaveValue(22);
    await user.click(screen.getByRole("radio", { name: "Windows" }));
    expect(port).toHaveValue(3389);

    await user.clear(port);
    await user.type(port, "2222");
    await user.click(screen.getByRole("radio", { name: "Linux" }));
    expect(port).toHaveValue(2222);
  });

  it("saves only the changed field of a server", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ ...WEB, port: 2200 });
    const { user, onSaved } = renderDialog({ server: WEB });

    expect(screen.getByRole("heading", { name: "Edit web-01" })).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();

    await user.clear(screen.getByLabelText("Port"));
    await user.type(screen.getByLabelText("Port"), "2200");
    expect(save).toBeEnabled();
    await user.click(save);

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1", { method: "PATCH", body: { port: 2200 } });
    expect(onSaved).toHaveBeenCalledWith({ ...WEB, port: 2200 });
  });

  it("does not move the port of a saved server when its OS changes", async () => {
    const { user } = renderDialog({ server: { ...WEB, port: 2222 } });

    await user.click(screen.getByRole("radio", { name: "Windows" }));
    expect(screen.getByLabelText("Port")).toHaveValue(2222);
  });

  it("registers a chosen sample interval", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ ...WEB, id: "s-2" });
    const { user } = renderDialog();
    const interval = screen.getByLabelText("Sample interval");

    expect(interval).toHaveValue(5);
    expect(interval).toHaveAttribute("min", "1");
    expect(interval).toHaveAttribute("max", "10");
    expect(interval).toHaveAttribute("step", "1");
    expect(interval).toBeRequired();
    expect(interval).toHaveAccessibleDescription("How often its metrics are read: 1 to 10 seconds.");
    expect(screen.getByText("seconds")).toBeInTheDocument();

    await user.clear(interval);
    await user.type(interval, "2");
    await user.type(screen.getByLabelText("Name"), "web-02");
    await user.type(screen.getByLabelText("Address"), "10.0.0.6");
    await user.click(screen.getByRole("button", { name: "Register server" }));

    expect(apiFetch).toHaveBeenCalledWith(
      "/servers",
      expect.objectContaining({ method: "POST", body: expect.objectContaining({ metrics_interval_seconds: 2 }) }),
    );
  });

  it("saves only the changed interval", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ ...WEB, metrics_interval_seconds: 10 });
    const { user } = renderDialog({ server: WEB });
    const interval = screen.getByLabelText("Sample interval");

    expect(interval).toHaveValue(5);
    await user.clear(interval);
    await user.type(interval, "10");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1", { method: "PATCH", body: { metrics_interval_seconds: 10 } });
  });

  it("copies a saved interval", () => {
    renderDialog({ server: { ...WEB, metrics_interval_seconds: 3 } });
    expect(screen.getByLabelText("Sample interval")).toHaveValue(3);
  });

  it("hides the interval for Windows and sends its saved value", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ ...WEB, id: "s-2" });
    const { user } = renderDialog();

    await user.clear(screen.getByLabelText("Sample interval"));
    await user.type(screen.getByLabelText("Sample interval"), "8");
    await user.click(screen.getByRole("radio", { name: "Windows" }));
    expect(screen.queryByLabelText("Sample interval")).toBeNull();

    await user.type(screen.getByLabelText("Name"), "win-01");
    await user.type(screen.getByLabelText("Address"), "10.0.0.7");
    await user.click(screen.getByRole("button", { name: "Register server" }));
    expect(apiFetch).toHaveBeenCalledWith(
      "/servers",
      expect.objectContaining({
        body: expect.objectContaining({ metrics_interval_seconds: 5, os: "windows" }),
      }),
    );

    await user.click(screen.getByRole("radio", { name: "Linux" }));
    expect(screen.getByLabelText("Sample interval")).toHaveValue(5);
  });

  it("an edited Windows switch sends no interval change", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ ...WEB, os: "windows", port: 3389 });
    const { user } = renderDialog({ server: WEB });

    await user.clear(screen.getByLabelText("Sample interval"));
    await user.type(screen.getByLabelText("Sample interval"), "8");
    await user.click(screen.getByRole("radio", { name: "Windows" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1", { method: "PATCH", body: { os: "windows", port: 3389 } });
  });

  it("shows no interval for a Windows server", () => {
    renderDialog({ server: { ...WEB, os: "windows", port: 3389 } });
    expect(screen.queryByLabelText("Sample interval")).toBeNull();
  });

  it("says what moving the server to another group means", async () => {
    const { user } = renderDialog({ server: WEB });
    const notice =
      "Moving web-01 to production changes who sees it: the people of staging lose it and those of production get it.";
    expect(screen.queryByText(notice)).not.toBeInTheDocument();

    await user.click(screen.getByRole("combobox", { name: "Server group" }));
    await user.click(await screen.findByRole("option", { name: "production" }));

    expect(screen.getByText(notice)).toBeInTheDocument();
  });

  it("shows a taken name", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(409, "server_name_taken"));
    const { user, onSaved, onStale } = renderDialog();

    await user.type(screen.getByLabelText("Name"), "web-01");
    await user.type(screen.getByLabelText("Address"), "10.0.0.6");
    await user.click(screen.getByRole("button", { name: "Register server" }));

    expect(await screen.findByText("A server with this name exists already.")).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
    expect(onStale).not.toHaveBeenCalled();
  });

  it("reports a refusal as stale", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(403, "forbidden"));
    const { user, onSaved, onStale } = renderDialog({ server: WEB });

    await user.clear(screen.getByLabelText("Role"));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1", { method: "PATCH", body: { role: null } });
    expect(await screen.findByText("You do not have the rights to do this.")).toBeInTheDocument();
    expect(onStale).toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  describe("Terminal accounts", () => {
    const WARNING =
      "A terminal as megoo can run megoo-ctl through sudo: stop or restart services, kill processes, " +
      "start or stop containers. Anyone with Connect SSH in this group could do that, " +
      "also people without Manage processes.";

    function withAccounts(accounts: string[]): Server {
      return { ...WEB, connection_settings: { username: "megoo", terminal_accounts: accounts } };
    }

    it("says what the list does", () => {
      renderDialog({ server: WEB });
      expect(screen.getByLabelText("Terminal accounts")).toHaveAccessibleDescription(
        "People with Connect SSH can open a terminal as one of these accounts. Empty: terminals are off.",
      );
    });

    it("saves an added account with the login account", async () => {
      vi.mocked(apiFetch).mockResolvedValue(WEB);
      const { user } = renderDialog({ server: WEB });

      await user.type(screen.getByLabelText("Terminal accounts"), "ops{Enter}");
      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(apiFetch).toHaveBeenCalledWith("/servers/s-1", {
        method: "PATCH",
        body: {
          connection_settings: { username: "megoo", terminal_accounts: ["ops"], vnc_port: null, command_account: null },
        },
      });
    });

    it("refuses root, an invalid name and a duplicate inline", async () => {
      const { user } = renderDialog({ server: withAccounts(["ops"]) });
      const input = screen.getByLabelText("Terminal accounts");

      await user.type(input, "root{Enter}");
      expect(screen.getByText("A terminal may not sign in as root.")).toBeInTheDocument();
      expect(input).toHaveAttribute("aria-invalid", "true");

      await user.clear(input);
      await user.type(input, "Ops{Enter}");
      expect(
        screen.getByText("Use a Linux user name: lowercase letters, digits, dots, dashes and underscores, up to 32."),
      ).toBeInTheDocument();

      await user.clear(input);
      await user.type(input, "ops{Enter}");
      expect(screen.getByText("ops is listed already.")).toBeInTheDocument();
      expect(screen.getAllByRole("button", { name: /^Remove account/ })).toHaveLength(1);
      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    });

    it("refuses a ninth account", async () => {
      const accounts = Array.from({ length: 8 }, (_, i) => `u${i}`);
      const { user } = renderDialog({ server: withAccounts(accounts) });

      await user.type(screen.getByLabelText("Terminal accounts"), "ops{Enter}");
      expect(screen.getByText("A server allows up to 8 terminal accounts.")).toBeInTheDocument();
      expect(screen.getAllByRole("button", { name: /^Remove account/ })).toHaveLength(8);
    });

    it("warns while the list holds the login account", async () => {
      const { user } = renderDialog({ server: WEB });

      expect(screen.queryByText(WARNING)).toBeNull();
      await user.type(screen.getByLabelText("Terminal accounts"), "megoo{Enter}");
      expect(screen.getByText(WARNING)).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "Remove account megoo" }));
      expect(screen.queryByText(WARNING)).toBeNull();
    });

    it("names the actual login account in the warning", async () => {
      const { user } = renderDialog({ server: WEB });

      await user.clear(screen.getByLabelText("Login account"));
      await user.type(screen.getByLabelText("Login account"), "platform");
      await user.type(screen.getByLabelText("Terminal accounts"), "platform{Enter}");
      expect(screen.getByText(/^A terminal as platform can run megoo-ctl through sudo/)).toBeInTheDocument();
    });

    it("is not shown for Windows", async () => {
      const { user } = renderDialog();
      expect(screen.getByLabelText("Terminal accounts")).toBeInTheDocument();
      await user.click(screen.getByRole("radio", { name: "Windows" }));
      expect(screen.queryByLabelText("Terminal accounts")).toBeNull();
    });
  });

  describe("VNC port", () => {
    const VNC_WARNING = "VNC is not encrypted and the server is not verified.";

    it("is empty and without a warning by default, and says what empty means", () => {
      renderDialog();

      expect(screen.getByLabelText("VNC port")).toHaveValue(null);
      const hint = /Connect desktop can open its desktop over VNC. Empty: no desktop over VNC.$/;
      expect(screen.getByText(hint)).toBeInTheDocument();
      expect(screen.queryByText(VNC_WARNING)).not.toBeInTheDocument();
    });

    it("registers a Linux server with a VNC port and warns", async () => {
      vi.mocked(apiFetch).mockResolvedValue(WEB);
      const { user } = renderDialog();

      await user.type(screen.getByLabelText("Name"), "web-02");
      await user.type(screen.getByLabelText("Address"), "10.0.0.6");
      await user.type(screen.getByLabelText("VNC port"), "5900");
      expect(screen.getByText(VNC_WARNING)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Register server" }));

      expect(vi.mocked(apiFetch).mock.calls[0][1]).toMatchObject({
        body: {
          connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: 5900, command_account: null },
        },
      });
    });

    it("takes ports from 1 to 65535", () => {
      renderDialog();

      const port = screen.getByLabelText("VNC port");
      expect(port).toHaveAttribute("min", "1");
      expect(port).toHaveAttribute("max", "65535");
      expect(port).not.toBeRequired();
    });

    it("clears a saved VNC port with null", async () => {
      const server: Server = {
        ...WEB,
        connection_settings: { ...WEB.connection_settings, vnc_port: 5901 },
        desktop_protocol: "vnc",
      };
      vi.mocked(apiFetch).mockResolvedValue(WEB);
      const { user } = renderDialog({ server });

      expect(screen.getByLabelText("VNC port")).toHaveValue(5901);
      await user.clear(screen.getByLabelText("VNC port"));
      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(apiFetch).toHaveBeenCalledWith("/servers/s-1", {
        method: "PATCH",
        body: {
          connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: null, command_account: null },
        },
      });
    });

    it("is not shown for Windows, which sends no VNC port", async () => {
      vi.mocked(apiFetch).mockResolvedValue(WEB);
      const { user } = renderDialog();

      await user.type(screen.getByLabelText("VNC port"), "5900");
      await user.click(screen.getByRole("radio", { name: "Windows" }));
      expect(screen.queryByLabelText("VNC port")).toBeNull();
      expect(screen.queryByText(VNC_WARNING)).toBeNull();
      await user.type(screen.getByLabelText("Name"), "win-01");
      await user.type(screen.getByLabelText("Address"), "10.0.0.7");
      await user.click(screen.getByRole("button", { name: "Register server" }));

      expect(vi.mocked(apiFetch).mock.calls[0][1]).toMatchObject({
        body: { os: "windows", connection_settings: { vnc_port: null } },
      });
    });
  });
  describe("Commands run as", () => {
    const HELP =
      "An account with full sudo that accepts only the commands key. Approved commands then run as root when they use sudo.";

    async function chooseCommandAccount(user: ReturnType<typeof userEvent.setup>) {
      await user.click(screen.getByRole("combobox", { name: "Commands run as" }));
      await user.click(await screen.findByRole("option", { name: "A command account" }));
    }

    it("runs commands as the login account by default", () => {
      renderDialog();

      expect(screen.getByRole("combobox", { name: "Commands run as" })).toHaveTextContent("megoo (the login account)");
      expect(screen.queryByLabelText("Command account")).toBeNull();
      expect(screen.getByText(HELP)).toBeInTheDocument();
    });

    it("sends a chosen command account, megoo-run by default", async () => {
      vi.mocked(apiFetch).mockResolvedValue(WEB);
      const { user } = renderDialog({ server: WEB });

      await chooseCommandAccount(user);
      expect(screen.getByLabelText("Command account")).toHaveValue("megoo-run");
      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(apiFetch).toHaveBeenCalledWith("/servers/s-1", {
        method: "PATCH",
        body: {
          connection_settings: {
            username: "megoo",
            terminal_accounts: [],
            vnc_port: null,
            command_account: "megoo-run",
          },
        },
      });
    });

    it("goes back to the login account with null", async () => {
      vi.mocked(apiFetch).mockResolvedValue(WEB);
      const server = { ...WEB, connection_settings: { ...WEB.connection_settings, command_account: "ops-run" } };
      const { user } = renderDialog({ server });

      expect(screen.getByLabelText("Command account")).toHaveValue("ops-run");
      await user.click(screen.getByRole("combobox", { name: "Commands run as" }));
      await user.click(await screen.findByRole("option", { name: "megoo (the login account)" }));
      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(vi.mocked(apiFetch).mock.calls[0][1]).toMatchObject({
        body: { connection_settings: { command_account: null } },
      });
    });

    it.each([
      ["root", "Commands may not run as root."],
      ["megoo", "The command account must not be the login account: choose megoo (the login account) instead."],
    ])("refuses %s", async (name, message) => {
      const { user } = renderDialog({ server: WEB });

      await chooseCommandAccount(user);
      await user.clear(screen.getByLabelText("Command account"));
      await user.type(screen.getByLabelText("Command account"), name);

      expect(screen.getByText(message)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    });

    it("is not shown for Windows, which sends no command account", async () => {
      vi.mocked(apiFetch).mockResolvedValue(WEB);
      const { user } = renderDialog();

      await chooseCommandAccount(user);
      await user.click(screen.getByRole("radio", { name: "Windows" }));
      expect(screen.queryByRole("combobox", { name: "Commands run as" })).toBeNull();
      expect(screen.queryByLabelText("Command account")).toBeNull();
      await user.type(screen.getByLabelText("Name"), "win-01");
      await user.type(screen.getByLabelText("Address"), "10.0.0.7");
      await user.click(screen.getByRole("button", { name: "Register server" }));

      expect(vi.mocked(apiFetch).mock.calls[0][1]).toMatchObject({
        body: { os: "windows", connection_settings: { command_account: null } },
      });
    });
  });
});
