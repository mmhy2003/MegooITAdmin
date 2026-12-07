import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DeleteSecretDialog } from "@/components/secrets/delete-secret-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { Secret } from "@/lib/secrets";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const SECRET: Secret = {
  id: "sec-1",
  name: "db-password",
  group_id: "g-staging",
  group_name: "staging",
  type: "database_credential",
  description: null,
  env_var: null,
  rotate_by: null,
  value_set_at: "2026-11-01T00:00:00Z",
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  server_ids: ["s-web"],
  last_used_at: null,
};

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function renderDialog() {
  const onDeleted = vi.fn();
  const onGone = vi.fn();
  const onOpenChange = vi.fn();
  render(
    <DeleteSecretDialog secret={SECRET} open onOpenChange={onOpenChange} onDeleted={onDeleted} onGone={onGone} />,
  );
  return { onDeleted, onGone, onOpenChange, user: userEvent.setup() };
}

describe("DeleteSecretDialog", () => {
  it("says what is deleted and asks once, without typing the name", () => {
    renderDialog();

    expect(screen.getByRole("heading", { name: "Delete db-password?" })).toBeInTheDocument();
    expect(
      screen.getByText("Its value, its allowed servers and its usage log are deleted. The audit log keeps its events."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete secret" })).toBeEnabled();
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("deletes the secret once, then calls onDeleted", async () => {
    vi.mocked(apiFetch).mockResolvedValue(undefined);
    const { user, onDeleted } = renderDialog();

    await user.click(screen.getByRole("button", { name: "Delete secret" }));

    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(apiFetch).toHaveBeenCalledWith("/secrets/sec-1", { method: "DELETE" });
    expect(onDeleted).toHaveBeenCalledTimes(1);
  });

  it("closes on Cancel without deleting", async () => {
    const { user, onOpenChange, onDeleted } = renderDialog();

    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(apiFetch).not.toHaveBeenCalled();
    expect(onDeleted).not.toHaveBeenCalled();
  });

  it("shows the sentence of a refusal", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(503, "vault_not_ready"));
    const { user, onDeleted } = renderDialog();

    await user.click(screen.getByRole("button", { name: "Delete secret" }));

    expect(
      await screen.findByText("The vault is not ready: the executor has not started yet. Nothing was saved."),
    ).toBeInTheDocument();
    expect(onDeleted).not.toHaveBeenCalled();
  });

  it("calls onGone when the secret no longer exists", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    const { user, onGone, onDeleted } = renderDialog();

    await user.click(screen.getByRole("button", { name: "Delete secret" }));

    expect(onGone).toHaveBeenCalledTimes(1);
    expect(onDeleted).not.toHaveBeenCalled();
  });
});
