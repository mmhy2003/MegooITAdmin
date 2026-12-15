import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { formatTime, ProfilePage, type Me } from "@/components/profile/profile-page";
import type { GrantOut } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const ME: Me = {
  user: { id: "u1", name: "Ada Owner", email: "owner@example.com", platform_role: "owner" },
  password_changed_at: "2026-11-20T09:30:00Z",
  totp_confirmed_at: "2026-11-20T09:31:00Z",
  recovery_codes_left: 10,
  grants: [],
};

const STAGING_ADMIN: GrantOut = {
  group_id: "g1",
  group_name: "staging",
  role: "admin",
  connect_ssh: true,
  connect_rdp: false,
  view_logs: true,
  view_processes: false,
  manage_processes: false,
  manage_services: false,
  run_playbooks: false,
  manage_playbooks: false,
  manage_secrets: false,
};

const ENROLMENT = { secret: "ABCDEFGHIJKLMNOP", uri: "otpauth://totp/x?secret=ABCDEFGHIJKLMNOP" };

let replace: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  replace = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  setTab(null);
});

function setTab(tab: string | null) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(tab ? { tab } : {}) as unknown as ReturnType<typeof useSearchParams>,
  );
}

const EMPTY_OPTIONS = {
  people: [],
  profiles: [],
  models: [],
  systems: [],
  categories: [],
  actions: [],
  servers: [],
  groups: [],
  tags: [],
};

function mockApi(password: () => Promise<unknown> = async () => ({ status: "ok" }), me: Me = ME) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/auth/me") return me;
    if (path === "/auth/sessions") return [];
    if (path === "/auth/password") return password();
    if (path === "/audit/options") return EMPTY_OPTIONS;
    if (path.startsWith("/audit/events?")) return { items: [], next_before: null };
    throw new Error(`unexpected ${path}`);
  });
}

describe("ProfilePage", () => {
  it("shows the name, the email and the Owner badge", async () => {
    mockApi();
    render(<ProfilePage />);

    expect(await screen.findByText("Ada Owner")).toBeInTheDocument();
    expect(screen.getByText("owner@example.com")).toBeInTheDocument();
    expect(screen.getByText("Owner")).toBeInTheDocument();
    expect(screen.getByText(`Last changed ${formatTime(ME.password_changed_at)}`)).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/auth/me");
    expect(await screen.findByRole("heading", { name: "Sessions" })).toBeInTheDocument();
  });

  it("shows that the Owner runs the platform", async () => {
    mockApi();
    render(<ProfilePage />);

    expect(await screen.findByRole("heading", { name: "Access" })).toBeInTheDocument();
    expect(screen.getByText("Runs the platform.")).toBeInTheDocument();
  });

  it("shows that an Auditor reads every group and holds no grants", async () => {
    mockApi(undefined, { ...ME, user: { ...ME.user, platform_role: "auditor" } });
    render(<ProfilePage />);

    expect(await screen.findByText("Auditor")).toBeInTheDocument();
    expect(screen.getByText("Reads every group. Holds none of the grants.")).toBeInTheDocument();
    expect(screen.queryByText("Owner")).not.toBeInTheDocument();
  });

  it("lists each group's role and the switches that are on", async () => {
    const operator: GrantOut = {
      ...STAGING_ADMIN,
      group_id: "g2",
      group_name: "production",
      role: "operator",
      connect_ssh: false,
      view_logs: false,
    };
    mockApi(undefined, { ...ME, user: { ...ME.user, platform_role: null }, grants: [STAGING_ADMIN, operator] });
    render(<ProfilePage />);

    expect(await screen.findByText("Admin in staging")).toBeInTheDocument();
    expect(screen.getByText("Connect SSH, View logs")).toBeInTheDocument();
    expect(screen.getByText("Operator in production")).toBeInTheDocument();
    expect(screen.getByText("No grants")).toBeInTheDocument();
    expect(screen.queryByText("Owner")).not.toBeInTheDocument();
  });

  it("lists Manage secrets for an Admin who holds it", async () => {
    mockApi(undefined, {
      ...ME,
      user: { ...ME.user, platform_role: null },
      grants: [{ ...STAGING_ADMIN, manage_secrets: true }],
    });
    render(<ProfilePage />);

    expect(await screen.findByText("Connect SSH, View logs, Manage secrets")).toBeInTheDocument();
  });

  it("says a person with no access to ask the Owner", async () => {
    mockApi(undefined, { ...ME, user: { ...ME.user, platform_role: null } });
    render(<ProfilePage />);

    expect(await screen.findByText("No access yet. Ask the Owner of this installation.")).toBeInTheDocument();
    expect(screen.queryByText("Owner")).not.toBeInTheDocument();
  });

  it("says when the profile cannot be loaded", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(0, "unreachable"));
    render(<ProfilePage />);

    expect(await screen.findByRole("alert")).toHaveTextContent("The server is not answering. Try again in a moment.");
  });

  it("shows when the authenticator was added and how many recovery codes are left", async () => {
    mockApi(undefined, { ...ME, recovery_codes_left: 3 });
    render(<ProfilePage />);

    expect(await screen.findByText("3 of 10 recovery codes left")).toBeInTheDocument();
    expect(screen.getByText(`Authenticator app added ${formatTime("2026-11-20T09:31:00Z")}`)).toBeInTheDocument();
  });

  it("opens the authenticator and the recovery codes dialogs", async () => {
    mockApi();
    render(<ProfilePage />);
    await screen.findByText("Ada Owner");
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Replace authenticator" }));
    expect(screen.getByRole("dialog", { name: "Replace authenticator" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "New recovery codes" }));
    expect(screen.getByRole("dialog", { name: "New recovery codes" })).toBeInTheDocument();
  });

  it("shows the notice and loads the profile again after the authenticator is replaced", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/auth/me") return ME;
      if (path === "/auth/sessions") return [];
      if (path === "/auth/mfa/enrol") return ENROLMENT;
      if (path === "/auth/mfa/enrol/confirm") return { recovery_codes: null };
      throw new Error(`unexpected ${path}`);
    });
    render(<ProfilePage />);
    await screen.findByText("Ada Owner");
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Replace authenticator" }));
    await user.type(screen.getByLabelText("Code"), "123456");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.type(await screen.findByLabelText("Code"), "654321");
    await user.click(screen.getByRole("button", { name: "Verify" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Authenticator replaced. Your other sessions were signed out.",
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(vi.mocked(apiFetch).mock.calls.filter(([path]) => path === "/auth/me")).toHaveLength(2);
  });

  it("opens the password dialog", async () => {
    mockApi();
    render(<ProfilePage />);
    await screen.findByText("Ada Owner");

    await userEvent.setup().click(screen.getByRole("button", { name: "Change password" }));

    expect(screen.getByRole("dialog", { name: "Change password" })).toBeInTheDocument();
  });

  it("closes the dialog, shows the notice and loads the profile again after a change", async () => {
    mockApi();
    render(<ProfilePage />);
    await screen.findByText("Ada Owner");
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Change password" }));
    await user.type(screen.getByLabelText("Current password"), "the old password");
    await user.type(screen.getByLabelText("New password"), "a new long password");
    await user.type(screen.getByLabelText("Repeat the new password"), "a new long password");
    await user.click(screen.getByRole("button", { name: "Change password" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Password changed. Your other sessions were signed out.");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(vi.mocked(apiFetch).mock.calls.filter(([path]) => path === "/auth/me")).toHaveLength(2);
  });
});

describe("ProfilePage tabs", () => {
  it("shows the Profile and Audit tabs, with Profile selected", async () => {
    mockApi();
    render(<ProfilePage />);

    expect(await screen.findByText("Ada Owner")).toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Profile", "Audit"]);
    expect(screen.getByRole("tab", { name: "Profile" })).toHaveAttribute("aria-selected", "true");
    expect(apiFetch).not.toHaveBeenCalledWith(expect.stringMatching(/^\/audit\/events/));
  });

  it("switches tabs by replacing the address without scrolling", async () => {
    mockApi();
    render(<ProfilePage />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("tab", { name: "Audit" }));
    expect(replace).toHaveBeenLastCalledWith("/profile?tab=audit", { scroll: false });
    await user.click(screen.getByRole("tab", { name: "Profile" }));
    expect(replace).toHaveBeenLastCalledWith("/profile", { scroll: false });
  });

  it("lists one's own events with person=<me> on ?tab=audit", async () => {
    setTab("audit");
    mockApi();
    render(<ProfilePage />);

    expect(await screen.findByText("No events match these filters")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Audit" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByText("Ada Owner")).not.toBeInTheDocument();
    const reads = vi.mocked(apiFetch).mock.calls.map(([path]) => path).filter((p) => p.startsWith("/audit/events?"));
    expect(reads.length).toBeGreaterThan(0);
    for (const path of reads) expect(new URLSearchParams(path.split("?")[1]).get("person")).toBe("u1");
  });
});

describe("formatTime", () => {
  it("formats a time in British English", () => {
    expect(formatTime("2026-11-20T09:30:00Z")).toMatch(/20 Nov 2026/);
  });
});
