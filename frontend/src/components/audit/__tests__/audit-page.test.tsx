import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuditPage } from "@/components/audit/audit-page";
import type { PlatformRole } from "@/lib/access";
import { apiFetch } from "@/lib/api";
import type { SessionList } from "@/lib/remote-sessions";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const EMPTY: SessionList = { items: [], has_more: false, people: [], servers: [] };

function mockMe(platform_role: PlatformRole | null) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/auth/me") {
      return {
        user: { id: "u-me", name: "Me", email: "me@example.com", platform_role },
        password_changed_at: "2026-11-01T00:00:00Z",
        totp_confirmed_at: null,
        recovery_codes_left: 10,
        grants: [],
      };
    }
    if (path.startsWith("/remote-sessions")) return EMPTY;
    throw new Error(`unexpected ${path}`);
  });
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

describe("AuditPage", () => {
  it("shows an Admin the placeholder", async () => {
    mockMe(null);
    render(<AuditPage />);

    expect(await screen.findByText("Not built yet")).toBeInTheDocument();
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(apiFetch).not.toHaveBeenCalledWith("/remote-sessions", expect.anything());
  });

  it.each<PlatformRole>(["owner", "auditor"])("shows the %s the Sessions view", async (role) => {
    mockMe(role);
    render(<AuditPage />);

    const tabs = await screen.findByRole("tablist");
    expect(tabs).toBeInTheDocument();
    const timeline = screen.getByRole("tab", { name: /Timeline/ });
    expect(timeline).toHaveAttribute("aria-disabled", "true");
    expect(timeline).toHaveAttribute("aria-selected", "false");
    expect(timeline).toHaveTextContent("Phase 4");
    expect(screen.getByRole("tab", { name: "Sessions" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("No sessions yet.")).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/remote-sessions", { background: false });
  });
});
