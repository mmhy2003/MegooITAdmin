import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EmbeddingModelDialog } from "@/components/settings/embedding-model-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { EmbeddingModelSettings } from "@/lib/embedding-model";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const NOT_SET_UP: EmbeddingModelSettings = {
  enabled: false,
  model: null,
  api_base: null,
  key_set: false,
  key_changed_at: null,
  updated_at: "2026-12-01T10:00:00Z",
  ready: 0,
  total: 5,
  last_failure: null,
  last_failure_at: null,
  retry_at: null,
};
const SET_UP: EmbeddingModelSettings = {
  ...NOT_SET_UP,
  enabled: true,
  model: "openai/embed",
  api_base: "https://embed.internal.example/v1",
  key_set: true,
  key_changed_at: "2026-12-01T10:00:00Z",
  ready: 5,
};
const SAVED_BODY = { enabled: true, model: "openai/embed", api_base: "https://embed.internal.example/v1" };
const AGAIN =
  "Every entry is prepared again for the new model. Until then, search by meaning finds only the entries that are " +
  "ready.";

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(SET_UP);
});

function renderDialog(settings: EmbeddingModelSettings) {
  const onSaved = vi.fn();
  render(<EmbeddingModelDialog settings={settings} open onOpenChange={vi.fn()} onSaved={onSaved} />);
  return { onSaved, user: userEvent.setup() };
}

const modelField = () => screen.getByRole("textbox", { name: "Model" });
const apiBaseField = () => screen.getByRole("textbox", { name: "API base (optional)" });

describe("EmbeddingModelDialog", () => {
  it("starts a new setup empty, with no saved key to keep or remove", () => {
    renderDialog(NOT_SET_UP);

    expect(screen.getByRole("dialog", { name: "Embedding model" })).toHaveAccessibleDescription(
      "Search by meaning compares the numbers this model gives for each text. Without it, agents search by words " +
        "alone.",
    );
    expect(screen.getByRole("switch", { name: "Search by meaning" })).not.toBeChecked();
    expect(modelField()).toHaveValue("");
    expect(modelField()).toBeRequired();
    expect(modelField()).toHaveAccessibleDescription("LiteLLM's name: the provider, then the model.");
    expect(apiBaseField()).toHaveValue("");
    const key = screen.getByLabelText("Model key");
    expect(key).toHaveAttribute("type", "password");
    expect(key).toHaveAttribute("autocomplete", "new-password");
    expect(key).not.toHaveAttribute("placeholder");
    expect(screen.queryByRole("checkbox", { name: "Remove the saved key" })).not.toBeInTheDocument();
  });

  it("shows the saved settings but never the key", () => {
    renderDialog(SET_UP);

    expect(screen.getByRole("switch", { name: "Search by meaning" })).toBeChecked();
    expect(modelField()).toHaveValue("openai/embed");
    expect(apiBaseField()).toHaveValue("https://embed.internal.example/v1");
    const key = screen.getByLabelText("Model key");
    expect(key).toHaveValue("");
    expect(key).toHaveAttribute("placeholder", "Saved, type to replace");
    expect(screen.getByRole("checkbox", { name: "Remove the saved key" })).not.toBeChecked();
  });

  it("keeps the saved key when none was typed", async () => {
    const { user, onSaved } = renderDialog(SET_UP);

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/embedding-model", { method: "PUT", body: SAVED_BODY });
    expect(onSaved).toHaveBeenCalled();
  });

  it("replaces the saved key with a typed one", async () => {
    const { user } = renderDialog(SET_UP);

    await user.type(screen.getByLabelText("Model key"), "sk-new");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/embedding-model", {
      method: "PUT",
      body: { ...SAVED_BODY, api_key: "sk-new" },
    });
  });

  it("removes the saved key", async () => {
    const { user } = renderDialog(SET_UP);

    await user.click(screen.getByRole("checkbox", { name: "Remove the saved key" }));
    expect(screen.getByLabelText("Model key")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/embedding-model", { method: "PUT", body: { ...SAVED_BODY, api_key: "" } });
  });

  it("sends a first setup, and says nothing about preparing entries again", async () => {
    const { user } = renderDialog(NOT_SET_UP);

    await user.click(screen.getByRole("switch", { name: "Search by meaning" }));
    await user.type(modelField(), "ollama/nomic-embed-text");
    await user.type(apiBaseField(), "http://ollama.lan:11434");
    expect(screen.queryByText(AGAIN)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/embedding-model", {
      method: "PUT",
      body: { enabled: true, model: "ollama/nomic-embed-text", api_base: "http://ollama.lan:11434" },
    });
  });

  it("warns that the key travels in clear to an http:// API base", async () => {
    const { user } = renderDialog(NOT_SET_UP);
    expect(apiBaseField()).toHaveAttribute("type", "url");
    expect(screen.queryByText("The model key then travels in clear.")).not.toBeInTheDocument();

    await user.type(apiBaseField(), "http://ollama.lan:11434");

    expect(apiBaseField()).toHaveAccessibleDescription("The model key then travels in clear.");
  });

  it("says every entry is prepared again when the model's name changes, until it is typed back", async () => {
    const { user } = renderDialog(SET_UP);
    expect(screen.queryByText(AGAIN)).not.toBeInTheDocument();

    await user.type(modelField(), "-2");
    expect(screen.getByText(AGAIN)).toBeInTheDocument();
    await user.type(modelField(), "{Backspace}{Backspace}");
    expect(screen.queryByText(AGAIN)).not.toBeInTheDocument();
  });

  it("says every entry is prepared again when the API base changes, but not for spaces the backend drops", async () => {
    const { user } = renderDialog({ ...SET_UP, api_base: null });

    await user.type(modelField(), " ");
    expect(screen.queryByText(AGAIN)).not.toBeInTheDocument();
    await user.type(apiBaseField(), "https://other.example");
    expect(screen.getByText(AGAIN)).toBeInTheDocument();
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
