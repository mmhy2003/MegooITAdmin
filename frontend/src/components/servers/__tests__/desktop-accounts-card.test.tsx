import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { formatTime } from "@/components/profile/profile-page";
import { DesktopAccountsCard } from "@/components/servers/desktop-accounts-card";
import { ApiError, apiFetch } from "@/lib/api";
import type { DesktopAccount } from "@/lib/desktop/accounts";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

function account(n: number, fields: Partial<DesktopAccount> = {}): DesktopAccount {
  return {
    id: `a-${n}`,
    username: `user${n}`,
    domain: null,
    label: `user${n}`,
    created_at: "2026-11-01T08:00:00Z",
    updated_at: "2026-11-01T08:00:00Z",
    ...fields,
  };
}

const ADMIN = account(1, {
  username: "Administrator",
  domain: "CORP",
  label: "CORP\\Administrator",
  updated_at: "2026-11-05T09:00:00Z",
});
const OPS = account(2, { username: "ops", label: "ops" });
const NOTE = "Passwords are kept sealed by MegooITAdmin until the vault exists; no one can read them back.";

let accounts: DesktopAccount[];

beforeEach(() => {
  accounts = [ADMIN, OPS];
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string; body?: unknown }) => {
    if (path === "/servers/s-1/desktop-accounts" && init === undefined) return accounts;
    if (path === "/servers/s-1/desktop-accounts") return account(3, { username: "new", label: "new" });
    if (init?.method === "DELETE") return undefined;
    if (init?.method === "PATCH") return ADMIN;
    throw new Error(`unexpected ${path}`);
  });
});

function renderCard(protocol: "rdp" | "vnc" = "rdp") {
  const onChanged = vi.fn();
  render(<DesktopAccountsCard serverId="s-1" protocol={protocol} onChanged={onChanged} />);
  return { onChanged, user: userEvent.setup() };
}

function row(label: string) {
  return within(screen.getByText(label).closest("li") as HTMLElement);
}

describe("DesktopAccountsCard", () => {
  it("lists the accounts with their dates and that a password is set, and the note on passwords", async () => {
    renderCard();

    expect(screen.getByRole("heading", { name: "Desktop accounts" })).toBeInTheDocument();
    const admin = await screen.findByText("CORP\\Administrator");
    expect(admin).toHaveClass("font-mono");
    const first = row("CORP\\Administrator");
    expect(first.getByText(`Added ${formatTime(ADMIN.created_at)}`)).toBeInTheDocument();
    expect(first.getByText(`Changed ${formatTime(ADMIN.updated_at)}`)).toBeInTheDocument();
    expect(first.getByText("Password set")).toBeInTheDocument();
    expect(row("ops").queryByText(/^Changed/)).not.toBeInTheDocument();
    expect(screen.getByText(NOTE)).toBeInTheDocument();
    expect(screen.getByText(/If a desktop fails because a password cannot be read, set it again/)).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1/desktop-accounts");
  });

  it("says desktops are off without an account", async () => {
    accounts = [];
    renderCard();

    expect(await screen.findByText("No desktop accounts: desktops are off for this server.")).toBeInTheDocument();
  });

  it("adds an account, then reads the list again and tells the page", async () => {
    const { user, onChanged } = renderCard();

    await screen.findByText("ops");
    await user.click(screen.getByRole("button", { name: "Add account" }));
    const dialog = within(screen.getByRole("dialog", { name: "Add a desktop account" }));
    await user.type(dialog.getByLabelText("User name"), "new");
    await user.type(dialog.getByLabelText("Password"), "pw");
    await user.type(dialog.getByLabelText("Confirm password"), "pw");
    accounts = [ADMIN, OPS, account(3, { username: "new", label: "new" })];
    await user.click(dialog.getByRole("button", { name: "Add account" }));

    expect(await screen.findByText("new")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onChanged).toHaveBeenCalled();
    const [, init] = vi.mocked(apiFetch).mock.calls.find(([, i]) => (i as { body?: unknown })?.body)!;
    expect(init).toEqual({ body: { username: "new", domain: null, password: "pw" } });
  });

  it("offers no Add at eight accounts", async () => {
    accounts = Array.from({ length: 8 }, (_, i) => account(i + 1));
    renderCard();

    await screen.findByText("user8");
    expect(screen.getByRole("button", { name: "Add account" })).toBeDisabled();
    expect(screen.getByText("A server allows up to 8 desktop accounts.")).toBeInTheDocument();
  });

  it("changes an account's password", async () => {
    const { user, onChanged } = renderCard();

    await screen.findByText("ops");
    await user.click(row("CORP\\Administrator").getByRole("button", { name: "Change" }));
    const dialog = within(screen.getByRole("dialog", { name: "Change CORP\\Administrator" }));
    await user.type(dialog.getByLabelText("Password"), "n3w");
    await user.type(dialog.getByLabelText("Confirm password"), "n3w");
    await user.click(dialog.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1/desktop-accounts/a-1", {
      method: "PATCH",
      body: { password: "n3w" },
    });
  });

  it("removes an account after asking", async () => {
    const { user, onChanged } = renderCard();

    await screen.findByText("ops");
    await user.click(row("ops").getByRole("button", { name: "Remove" }));
    const dialog = within(screen.getByRole("dialog", { name: "Remove ops?" }));
    expect(apiFetch).not.toHaveBeenCalledWith("/servers/s-1/desktop-accounts/a-2", { method: "DELETE" });
    accounts = [ADMIN];
    await user.click(dialog.getByRole("button", { name: "Remove account" }));

    expect(apiFetch).toHaveBeenCalledWith("/servers/s-1/desktop-accounts/a-2", { method: "DELETE" });
    await waitFor(() => expect(screen.queryByText("ops")).not.toBeInTheDocument());
    expect(onChanged).toHaveBeenCalled();
  });

  it("shows why the list could not be read", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(500, "error"));
    renderCard();

    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
