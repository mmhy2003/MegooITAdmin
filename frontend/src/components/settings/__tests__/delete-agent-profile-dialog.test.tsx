import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DeleteAgentProfileDialog } from "@/components/settings/delete-agent-profile-dialog";
import { type AgentProfile, DEFAULT_LIMITS } from "@/lib/agent-profiles";
import { ApiError, apiFetch } from "@/lib/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const TRIAGE: AgentProfile = {
  id: "p1",
  name: "Triage",
  backend: "litellm",
  agent: null,
  model: "openrouter/anthropic/claude-sonnet-4.5",
  api_base: null,
  key_set: true,
  key_changed_at: null,
  system_instructions: null,
  ...DEFAULT_LIMITS,
  groups_allowed: 5,
  groups_total: 5,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
};

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function renderDialog(props: Partial<Parameters<typeof DeleteAgentProfileDialog>[0]> = {}) {
  const onDeleted = vi.fn();
  const onOpenChange = vi.fn();
  render(
    <DeleteAgentProfileDialog
      profile={TRIAGE}
      open
      onOpenChange={onOpenChange}
      onDeleted={onDeleted}
      {...props}
    />,
  );
  return { onDeleted, onOpenChange, user: userEvent.setup() };
}

describe("DeleteAgentProfileDialog", () => {
  it("names the profile and says what happens to its sessions", () => {
    renderDialog();

    expect(screen.getByRole("heading", { name: "Delete Triage?" })).toBeInTheDocument();
    expect(
      screen.getByText(
        "Open agent sessions using it end at their next message. Their records stay, and so does the audit log.",
      ),
    ).toBeInTheDocument();
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("deletes the profile only after Delete profile", async () => {
    vi.mocked(apiFetch).mockResolvedValue(undefined);
    const { user, onDeleted } = renderDialog();

    await user.click(screen.getByRole("button", { name: "Delete profile" }));

    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles/p1", { method: "DELETE" });
    expect(onDeleted).toHaveBeenCalled();
  });

  it("closes on Cancel without deleting", async () => {
    const { user, onOpenChange, onDeleted } = renderDialog();

    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(apiFetch).not.toHaveBeenCalled();
    expect(onDeleted).not.toHaveBeenCalled();
  });

  it("shows a refusal", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    const { user, onDeleted } = renderDialog();

    await user.click(screen.getByRole("button", { name: "Delete profile" }));

    expect(await screen.findByText("It does not exist, or you cannot see it.")).toBeInTheDocument();
    expect(onDeleted).not.toHaveBeenCalled();
  });

  it("is closed without a profile", () => {
    renderDialog({ profile: null, open: false });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
