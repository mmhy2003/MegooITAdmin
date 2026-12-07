import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RotateDialog } from "@/components/secrets/rotate-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import { VALUE_RULE, type Secret } from "@/lib/secrets";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const SECRET: Secret = {
  id: "sec-1",
  name: "db-password",
  group_id: "g-staging",
  group_name: "staging",
  type: "database_credential",
  description: null,
  env_var: "DB_PASSWORD",
  rotate_by: "2027-01-01",
  value_set_at: "2026-11-01T00:00:00Z",
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  server_ids: [],
  last_used_at: null,
};
const VALUE = "correct horse battery";

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(SECRET);
});

function renderDialog(secret: Secret = SECRET) {
  const onRotated = vi.fn();
  const onGone = vi.fn();
  const onOpenChange = vi.fn();
  const all = { secret, open: true, onOpenChange, onRotated, onGone };
  const { rerender } = render(<RotateDialog {...all} />);
  return {
    onRotated,
    onGone,
    user: userEvent.setup(),
    reopen: (open: boolean) => rerender(<RotateDialog {...all} open={open} />),
  };
}

describe("RotateDialog", () => {
  it("sends the new value and the next rotation date", async () => {
    const { user, onRotated } = renderDialog();

    expect(screen.getByRole("heading", { name: "Rotate the value of db-password" })).toBeInTheDocument();
    expect(
      screen.getByText("The old value is gone at once. Commands that use it get the new one."),
    ).toBeInTheDocument();
    const value = screen.getByLabelText("Value");
    expect(value).toHaveAttribute("type", "password");
    expect(value).toHaveAttribute("autocomplete", "new-password");
    expect(screen.getByLabelText("Next rotation")).toHaveValue("2027-01-01");

    await user.type(value, VALUE);
    await user.click(screen.getByRole("button", { name: "Rotate value" }));

    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(apiFetch).toHaveBeenCalledWith("/secrets/sec-1/value", {
      method: "PUT",
      body: { value: VALUE, rotate_by: "2027-01-01" },
    });
    expect(onRotated).toHaveBeenCalledTimes(1);
  });

  it("sends a cleared rotation date as null", async () => {
    const { user } = renderDialog();

    await user.type(screen.getByLabelText("Value"), VALUE);
    await user.clear(screen.getByLabelText("Next rotation"));
    await user.click(screen.getByRole("button", { name: "Rotate value" }));

    expect(apiFetch).toHaveBeenCalledWith("/secrets/sec-1/value", {
      method: "PUT",
      body: { value: VALUE, rotate_by: null },
    });
  });

  it("starts with no date when the secret has none", () => {
    renderDialog({ ...SECRET, rotate_by: null });

    expect(screen.getByLabelText("Next rotation")).toHaveValue("");
  });

  it("gives an SSH key a multi-line box", () => {
    renderDialog({ ...SECRET, type: "ssh_key" });

    const value = screen.getByLabelText("Value");
    expect(value.tagName).toBe("TEXTAREA");
    expect(value).toHaveAttribute("autocomplete", "off");
  });

  it("sends nothing for a short value and says why", async () => {
    const { user, onRotated } = renderDialog();

    await user.type(screen.getByLabelText("Value"), "1234567");
    await user.click(screen.getByRole("button", { name: "Rotate value" }));

    expect(apiFetch).not.toHaveBeenCalled();
    expect(onRotated).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Value")).toHaveAccessibleDescription("A value needs at least 8 characters.");
  });

  it("says the vault is not ready", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(503, "vault_not_ready"));
    const { user, onRotated } = renderDialog();

    await user.type(screen.getByLabelText("Value"), VALUE);
    await user.click(screen.getByRole("button", { name: "Rotate value" }));

    expect(
      await screen.findByText("The vault is not ready: the executor has not started yet. Nothing was saved."),
    ).toBeInTheDocument();
    expect(onRotated).not.toHaveBeenCalled();
  });

  it("shows the value rule when the backend refuses the value", async () => {
    vi.mocked(apiFetch).mockRejectedValue(
      new ApiError(422, "validation_error", { detail: [{ loc: ["body", "value"], msg: "too short" }] }),
    );
    const { user } = renderDialog();

    await user.type(screen.getByLabelText("Value"), VALUE);
    await user.click(screen.getByRole("button", { name: "Rotate value" }));

    expect(await screen.findByText(VALUE_RULE)).toBeInTheDocument();
    expect(screen.getByLabelText("Value")).toHaveAccessibleDescription(VALUE_RULE);
  });

  it("calls onGone when the secret no longer exists", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    const { user, onGone, onRotated } = renderDialog();

    await user.type(screen.getByLabelText("Value"), VALUE);
    await user.click(screen.getByRole("button", { name: "Rotate value" }));

    expect(onGone).toHaveBeenCalledTimes(1);
    expect(onRotated).not.toHaveBeenCalled();
  });

  it("shows an empty value after a close and a reopen", async () => {
    const { user, reopen } = renderDialog();

    await user.type(screen.getByLabelText("Value"), VALUE);
    reopen(false);
    reopen(true);

    expect(screen.getByLabelText("Value")).toHaveValue("");
  });
});
