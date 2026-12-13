import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SecretDialog } from "@/components/secrets/secret-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import { VALUE_RULE, type Secret } from "@/lib/secrets";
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
const PROD: Server = { ...WEB, id: "s-prod", name: "api-01", group_id: "g-prod", group_name: "prod" };
const GROUPS = [
  { id: "g-staging", name: "staging" },
  { id: "g-prod", name: "prod" },
];
const SECRET: Secret = {
  id: "sec-1",
  name: "db-password",
  group_id: "g-staging",
  group_name: "staging",
  type: "database_credential",
  description: "The app's database",
  env_var: "DB_PASSWORD",
  rotate_by: "2027-01-01",
  value_set_at: "2026-11-01T00:00:00Z",
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  server_ids: ["s-web"],
  last_used_at: null,
};
const VALUE = "correct horse battery";

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(SECRET);
});

function renderDialog(props: Partial<Parameters<typeof SecretDialog>[0]> = {}) {
  const onSaved = vi.fn();
  const onGone = vi.fn();
  const onOpenChange = vi.fn();
  const all = {
    secret: null,
    open: true,
    onOpenChange,
    groups: GROUPS,
    platform: false,
    servers: [WEB, PROD],
    onSaved,
    onGone,
    ...props,
  };
  const { rerender } = render(<SecretDialog {...all} />);
  return {
    onSaved,
    onGone,
    onOpenChange,
    user: userEvent.setup(),
    reopen: (open: boolean) => rerender(<SecretDialog {...all} open={open} />),
  };
}

async function choose(user: ReturnType<typeof userEvent.setup>, select: string, option: string) {
  await user.click(screen.getByRole("combobox", { name: select }));
  await user.click(await screen.findByRole("option", { name: option }));
}

// Pasting rather than typing keeps the long fields quick when the whole suite runs in parallel.
async function enter(user: ReturnType<typeof userEvent.setup>, field: HTMLElement, text: string) {
  await user.click(field);
  await user.paste(text);
}

async function fillNew(user: ReturnType<typeof userEvent.setup>, value = VALUE) {
  await enter(user, screen.getByRole("textbox", { name: "Name" }), "db-password");
  await enter(user, screen.getByLabelText("Value"), value);
}

describe("SecretDialog, new", () => {
  it("creates a secret with the exact body, empty optional fields as null", async () => {
    const { user, onSaved } = renderDialog();

    expect(screen.getByRole("heading", { name: "New secret" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveAccessibleDescription(
      "Letters, digits, dot, dash and underscore, up to 64.",
    );
    expect(screen.getByRole("combobox", { name: "Group" })).toHaveTextContent("staging");
    expect(screen.getByRole("combobox", { name: "Type" })).toHaveTextContent("Password");

    await fillNew(user);
    await enter(user, screen.getByRole("textbox", { name: "Environment variable" }), "DB_PASSWORD");
    await user.click(screen.getByRole("checkbox", { name: "web-01" }));
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(apiFetch).toHaveBeenCalledWith("/secrets", {
      method: "POST",
      body: {
        name: "db-password",
        group_id: "g-staging",
        type: "password",
        description: null,
        env_var: "DB_PASSWORD",
        rotate_by: null,
        value: VALUE,
        server_ids: ["s-web"],
      },
    });
    expect(onSaved).toHaveBeenCalled();
  });

  it("sends the description, the type and the rotation date when given", async () => {
    const { user } = renderDialog();

    await fillNew(user);
    await choose(user, "Type", "API token");
    await enter(user, screen.getByRole("textbox", { name: "Description" }), "The billing API");
    await user.type(screen.getByLabelText("Rotate by"), "2027-03-01");
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(apiFetch).toHaveBeenCalledWith("/secrets", {
      method: "POST",
      body: expect.objectContaining({ type: "api_token", description: "The billing API", rotate_by: "2027-03-01" }),
    });
  });

  it("gives an SSH key a multi-line box and a password a masked field", async () => {
    const { user } = renderDialog();

    const password = screen.getByLabelText("Value");
    expect(password.tagName).toBe("INPUT");
    expect(password).toHaveAttribute("type", "password");
    expect(password).toHaveAttribute("autocomplete", "new-password");
    expect(screen.queryByRole("button", { name: /show/i })).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/confirm/i)).not.toBeInTheDocument();

    await choose(user, "Type", "SSH key");

    const key = screen.getByRole("textbox", { name: "Value" });
    expect(key.tagName).toBe("TEXTAREA");
    expect(key).toHaveAttribute("rows", "6");
    expect(key).toHaveAttribute("autocomplete", "off");
    expect(key).toHaveAttribute("spellcheck", "false");
  });

  it("refuses a short value without sending anything", async () => {
    const { user } = renderDialog();

    await fillNew(user, "short");
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(screen.getByLabelText("Value")).toHaveAccessibleDescription("A value needs at least 8 characters.");
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("asks for a value without sending anything", async () => {
    const { user } = renderDialog();

    await user.type(screen.getByRole("textbox", { name: "Name" }), "db-password");
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(screen.getByText("Enter the value.")).toBeInTheDocument();
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it.each([
    [new ApiError(409, "secret_name_taken"), "A secret with this name exists already."],
    [new ApiError(422, "env_var_reserved"), "The shell uses this environment variable name. Choose another."],
    [
      new ApiError(503, "vault_not_ready"),
      "The vault is not ready: the executor has not started yet. Nothing was saved.",
    ],
  ])("shows the refusal %s", async (error, sentence) => {
    vi.mocked(apiFetch).mockRejectedValue(error);
    const { user, onSaved } = renderDialog();

    await fillNew(user);
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(await screen.findByText(sentence)).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("shows the value rule when the API refuses the value", async () => {
    vi.mocked(apiFetch).mockRejectedValue(
      new ApiError(422, "validation_error", { detail: [{ loc: ["body", "value"], msg: "too short" }] }),
    );
    const { user } = renderDialog();

    await fillNew(user);
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(await screen.findByText(VALUE_RULE)).toBeInTheDocument();
    expect(screen.getByLabelText("Value")).toHaveAccessibleDescription(VALUE_RULE);
  });

  it("clears the servers when the group changes", async () => {
    const { user } = renderDialog();

    await fillNew(user);
    await user.click(screen.getByRole("checkbox", { name: "web-01" }));
    await choose(user, "Group", "prod");
    expect(screen.queryByRole("checkbox", { name: "web-01" })).not.toBeInTheDocument();
    await choose(user, "Group", "staging");
    expect(screen.getByRole("checkbox", { name: "web-01" })).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(apiFetch).toHaveBeenCalledWith("/secrets", {
      method: "POST",
      body: expect.objectContaining({ group_id: "g-staging", server_ids: [] }),
    });
  });

  it("offers Platform only when the person may manage platform secrets", async () => {
    const { user } = renderDialog();

    await user.click(screen.getByRole("combobox", { name: "Group" }));
    expect(await screen.findByRole("option", { name: "prod" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Platform (no group)" })).not.toBeInTheDocument();
  });

  it("creates a platform secret allowed on a server of any group", async () => {
    const { user } = renderDialog({ platform: true });

    await fillNew(user);
    await choose(user, "Group", "Platform (no group)");
    await user.click(screen.getByRole("checkbox", { name: "api-01" }));
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(apiFetch).toHaveBeenCalledWith("/secrets", {
      method: "POST",
      body: expect.objectContaining({ group_id: null, server_ids: ["s-prod"] }),
    });
  });

  it("defaults to Platform when the person manages no group", () => {
    renderDialog({ platform: true, groups: [] });
    expect(screen.getByRole("combobox", { name: "Group" })).toHaveTextContent("Platform (no group)");
  });

  it("shows an empty value after a cancel and a reopen", async () => {
    const { user, onOpenChange, reopen } = renderDialog();

    await user.type(screen.getByLabelText("Value"), VALUE);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);

    reopen(false);
    reopen(true);

    expect(screen.getByLabelText("Value")).toHaveValue("");
  });

  it("starts with a given value and type", () => {
    renderDialog({ initial: { value: "ghp_abcdefghijklmnop", type: "api_token" } });

    expect(screen.getByRole("combobox", { name: "Type" })).toHaveTextContent("API token");
    expect(screen.getByLabelText("Value")).toHaveValue("ghp_abcdefghijklmnop");
  });

  it("tells the caller the created secret before onSaved", async () => {
    const order: string[] = [];
    const onCreated = vi.fn(() => order.push("created"));
    const { user, onSaved } = renderDialog({
      initial: { value: "ghp_abcdefghijklmnop", type: "api_token" },
      onCreated,
    });
    onSaved.mockImplementation(() => order.push("saved"));

    await enter(user, screen.getByRole("textbox", { name: "Name" }), "github-token");
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(apiFetch).toHaveBeenCalledWith("/secrets", {
      method: "POST",
      body: expect.objectContaining({ name: "github-token", type: "api_token", value: "ghp_abcdefghijklmnop" }),
    });
    expect(onCreated).toHaveBeenCalledWith(SECRET);
    expect(order).toEqual(["created", "saved"]);
  });
});

describe("SecretDialog, edit", () => {
  it("shows name, group and type as text, and sends only the changed field", async () => {
    const { user, onSaved } = renderDialog({ secret: SECRET });

    expect(screen.getByRole("heading", { name: "Edit db-password" })).toBeInTheDocument();
    expect(screen.getByText("db-password", { selector: "dd" })).toBeInTheDocument();
    expect(screen.getByText("staging", { selector: "dd" })).toBeInTheDocument();
    expect(screen.getByText("Database credential", { selector: "dd" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Name" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Value")).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Environment variable" })).toHaveValue("DB_PASSWORD");
    expect(screen.getByLabelText("Rotate by")).toHaveValue("2027-01-01");

    const description = screen.getByRole("textbox", { name: "Description" });
    await user.clear(description);
    await user.type(description, "The billing database");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/secrets/sec-1", {
      method: "PATCH",
      body: { description: "The billing database" },
    });
    expect(onSaved).toHaveBeenCalled();
  });

  it("sends null for a cleared field", async () => {
    const { user } = renderDialog({ secret: SECRET });

    await user.clear(screen.getByRole("textbox", { name: "Environment variable" }));
    await user.clear(screen.getByLabelText("Rotate by"));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/secrets/sec-1", {
      method: "PATCH",
      body: { env_var: null, rotate_by: null },
    });
  });

  it("says nothing has changed without a request", async () => {
    const { user, onSaved } = renderDialog({ secret: SECRET });

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(screen.getByText("Nothing has changed.")).toBeInTheDocument();
    expect(apiFetch).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("shows Platform for a platform secret", () => {
    renderDialog({ secret: { ...SECRET, group_id: null, group_name: null }, platform: true });
    expect(screen.getByText("Platform", { selector: "dd" })).toBeInTheDocument();
  });

  it("calls onGone when the secret is gone", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    const { user, onGone, onSaved } = renderDialog({ secret: SECRET });

    await user.type(screen.getByRole("textbox", { name: "Description" }), "!");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(onGone).toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });
});
