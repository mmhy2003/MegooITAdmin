import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DesktopAccountDialog } from "@/components/servers/desktop-account-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { DesktopAccount } from "@/lib/desktop/accounts";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const ACCOUNT: DesktopAccount = {
  id: "a-1",
  username: "Administrator",
  domain: "CORP",
  label: "CORP\\Administrator",
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-02T00:00:00Z",
};

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function renderDialog(protocol: "rdp" | "vnc" = "rdp", account: DesktopAccount | null = null) {
  const onSaved = vi.fn();
  const onOpenChange = vi.fn();
  render(
    <DesktopAccountDialog
      serverId="s-1"
      protocol={protocol}
      account={account}
      open
      onOpenChange={onOpenChange}
      onSaved={onSaved}
    />,
  );
  return { onSaved, onOpenChange, user: userEvent.setup() };
}

describe("DesktopAccountDialog", () => {
  it("adds a Windows account with its domain, without the confirmation in the body", async () => {
    vi.mocked(apiFetch).mockResolvedValue(ACCOUNT);
    const { user, onSaved } = renderDialog();

    expect(screen.getByRole("heading", { name: "Add a desktop account" })).toBeInTheDocument();
    await user.type(screen.getByLabelText("User name"), "Administrator");
    await user.type(screen.getByLabelText("Domain"), "CORP");
    await user.type(screen.getByLabelText("Password"), "s3cret!");
    await user.type(screen.getByLabelText("Confirm password"), "s3cret!");
    await user.click(screen.getByRole("button", { name: "Add account" }));

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1/desktop-accounts", {
      body: { username: "Administrator", domain: "CORP", password: "s3cret!" },
    });
    expect(onSaved).toHaveBeenCalledWith(ACCOUNT);
  });

  it("needs a user name for Windows, and a password on add", async () => {
    const { user } = renderDialog();

    const add = screen.getByRole("button", { name: "Add account" });
    expect(add).toBeDisabled();
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.type(screen.getByLabelText("Confirm password"), "pw");
    expect(add).toBeDisabled();
    await user.type(screen.getByLabelText("User name"), "admin");
    expect(add).toBeEnabled();
  });

  it("refuses passwords that do not match", async () => {
    const { user } = renderDialog();

    await user.type(screen.getByLabelText("User name"), "admin");
    await user.type(screen.getByLabelText("Password"), "one");
    await user.type(screen.getByLabelText("Confirm password"), "two");

    expect(screen.getByText("The passwords do not match.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add account" })).toBeDisabled();
  });

  it("refuses a backslash in the user name", async () => {
    const { user } = renderDialog();

    await user.type(screen.getByLabelText("User name"), "CORP\\admin");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.type(screen.getByLabelText("Confirm password"), "pw");

    expect(screen.getByText("Put the domain in its own field: a user name has no \\.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add account" })).toBeDisabled();
  });

  it("adds a VNC password without a user name and offers no domain", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ ...ACCOUNT, username: null, domain: null, label: "VNC password" });
    const { user } = renderDialog("vnc");

    expect(screen.queryByLabelText("Domain")).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Password"), "vncpw");
    await user.type(screen.getByLabelText("Confirm password"), "vncpw");
    await user.click(screen.getByRole("button", { name: "Add account" }));

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1/desktop-accounts", {
      body: { username: null, domain: null, password: "vncpw" },
    });
  });

  it("changes only the password, never prefilled", async () => {
    vi.mocked(apiFetch).mockResolvedValue(ACCOUNT);
    const { user, onSaved } = renderDialog("rdp", ACCOUNT);

    expect(screen.getByRole("heading", { name: "Change CORP\\Administrator" })).toBeInTheDocument();
    expect(screen.getByLabelText("User name")).toHaveValue("Administrator");
    expect(screen.getByLabelText("Domain")).toHaveValue("CORP");
    expect(screen.getByLabelText("Password")).toHaveValue("");
    expect(screen.getByText("Empty: the password stays as it is.")).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();

    await user.type(screen.getByLabelText("Password"), "n3w");
    await user.type(screen.getByLabelText("Confirm password"), "n3w");
    await user.click(save);

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1/desktop-accounts/a-1", {
      method: "PATCH",
      body: { password: "n3w" },
    });
    expect(onSaved).toHaveBeenCalledWith(ACCOUNT);
  });

  it("changes the domain, clearing it with null, and keeps the password", async () => {
    vi.mocked(apiFetch).mockResolvedValue(ACCOUNT);
    const { user } = renderDialog("rdp", ACCOUNT);

    await user.clear(screen.getByLabelText("Domain"));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1/desktop-accounts/a-1", {
      method: "PATCH",
      body: { domain: null },
    });
  });

  it.each([
    ["account_exists", "This server has that account already."],
    ["too_many_accounts", "A server allows up to 8 desktop accounts."],
    ["username_required", "A Windows desktop needs a user name."],
  ])("shows %s", async (detail, text) => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(409, detail));
    const { user, onSaved } = renderDialog();

    await user.type(screen.getByLabelText("User name"), "admin");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.type(screen.getByLabelText("Confirm password"), "pw");
    await user.click(screen.getByRole("button", { name: "Add account" }));

    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });
});
