import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DecisionModelDialog } from "@/components/settings/decision-model-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import { DEFAULT_MODEL, type DecisionModelSettings } from "@/lib/decision-model";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const NOT_SET_UP: DecisionModelSettings = {
  enabled: false,
  model: null,
  api_base: null,
  key_set: false,
  key_changed_at: null,
  updated_at: "2026-12-01T10:00:00Z",
};
const SET_UP: DecisionModelSettings = {
  ...NOT_SET_UP,
  enabled: true,
  model: "openai/jev",
  api_base: "https://jev.internal.example/v1",
  key_set: true,
  key_changed_at: "2026-12-01T10:00:00Z",
};
const SAVED_BODY = { enabled: true, model: "openai/jev", api_base: "https://jev.internal.example/v1" };

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(SET_UP);
});

function renderDialog(settings: DecisionModelSettings) {
  const onSaved = vi.fn();
  render(<DecisionModelDialog settings={settings} open onOpenChange={vi.fn()} onSaved={onSaved} />);
  return { onSaved, user: userEvent.setup() };
}

describe("DecisionModelDialog", () => {
  it("starts a new setup at the default model, with no saved key to keep or remove", () => {
    renderDialog(NOT_SET_UP);

    expect(screen.getByRole("switch", { name: "Ask the decision model" })).not.toBeChecked();
    const model = screen.getByRole("textbox", { name: "Model" });
    expect(model).toHaveValue(DEFAULT_MODEL);
    expect(model).toBeRequired();
    expect(model).toHaveAccessibleDescription("LiteLLM's name: the provider, then the model.");
    expect(screen.getByRole("textbox", { name: "API base (optional)" })).toHaveValue("");
    const key = screen.getByLabelText("Model key");
    expect(key).toHaveAttribute("type", "password");
    expect(key).toHaveAttribute("autocomplete", "new-password");
    expect(key).not.toHaveAttribute("placeholder");
    expect(screen.queryByRole("checkbox", { name: "Remove the saved key" })).not.toBeInTheDocument();
  });

  it("shows the saved settings but never the key", () => {
    renderDialog(SET_UP);

    expect(screen.getByRole("switch", { name: "Ask the decision model" })).toBeChecked();
    expect(screen.getByRole("textbox", { name: "Model" })).toHaveValue("openai/jev");
    expect(screen.getByRole("textbox", { name: "API base (optional)" })).toHaveValue(
      "https://jev.internal.example/v1",
    );
    const key = screen.getByLabelText("Model key");
    expect(key).toHaveValue("");
    expect(key).toHaveAttribute("placeholder", "Saved, type to replace");
    expect(screen.getByRole("checkbox", { name: "Remove the saved key" })).not.toBeChecked();
  });

  it("keeps the saved key when none was typed", async () => {
    const { user, onSaved } = renderDialog(SET_UP);

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/decision-model", { method: "PUT", body: SAVED_BODY });
    expect(onSaved).toHaveBeenCalled();
  });

  it("replaces the saved key with a typed one", async () => {
    const { user } = renderDialog(SET_UP);

    await user.type(screen.getByLabelText("Model key"), "sk-or-v1-new");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/decision-model", {
      method: "PUT",
      body: { ...SAVED_BODY, api_key: "sk-or-v1-new" },
    });
  });

  it("removes the saved key", async () => {
    const { user } = renderDialog(SET_UP);

    await user.click(screen.getByRole("checkbox", { name: "Remove the saved key" }));
    expect(screen.getByLabelText("Model key")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/decision-model", {
      method: "PUT",
      body: { ...SAVED_BODY, api_key: "" },
    });
  });

  it("warns that the key travels in clear to an http:// API base", async () => {
    const { user } = renderDialog(NOT_SET_UP);
    const apiBase = screen.getByRole("textbox", { name: "API base (optional)" });
    expect(apiBase).toHaveAttribute("type", "url");
    expect(screen.queryByText("The model key then travels in clear.")).not.toBeInTheDocument();

    await user.type(apiBase, "http://jev.lan:4000");

    expect(apiBase).toHaveAccessibleDescription("The model key then travels in clear.");
  });

  it("sends the switch's value", async () => {
    const { user } = renderDialog(NOT_SET_UP);

    await user.click(screen.getByRole("switch", { name: "Ask the decision model" }));
    await user.type(screen.getByLabelText("Model key"), "sk-or-v1-first");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/decision-model", {
      method: "PUT",
      body: { enabled: true, model: DEFAULT_MODEL, api_base: "", api_key: "sk-or-v1-first" },
    });
  });

  it("shows why the save was refused when the vault is not ready", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(503, "vault_not_ready"));
    const { user, onSaved } = renderDialog(SET_UP);

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText("The vault is not ready: the executor has not started yet. Nothing was saved."),
    ).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });
});
