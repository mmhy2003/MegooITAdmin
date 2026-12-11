import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AgentProfileDialog } from "@/components/settings/agent-profile-dialog";
import { type AgentProfile, DEFAULT_LIMITS } from "@/lib/agent-profiles";
import { ApiError, apiFetch } from "@/lib/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const TRIAGE: AgentProfile = {
  id: "p1",
  name: "Triage",
  backend: "litellm",
  model: "openrouter/anthropic/claude-sonnet-4.5",
  api_base: "https://llm.internal.example/v1",
  key_set: true,
  key_changed_at: "2026-12-01T10:00:00Z",
  system_instructions: "Read first.",
  timeout_seconds: 300,
  max_commands: 10,
  token_budget: 500000,
  groups_allowed: 5,
  groups_total: 5,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
};
const TRIAGE_BODY = {
  name: "Triage",
  model: "openrouter/anthropic/claude-sonnet-4.5",
  api_base: "https://llm.internal.example/v1",
  system_instructions: "Read first.",
  timeout_seconds: 300,
  max_commands: 10,
  token_budget: 500000,
};

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(TRIAGE);
});

function renderDialog(profile: AgentProfile | null) {
  const onSaved = vi.fn();
  const view = render(<AgentProfileDialog profile={profile} open onOpenChange={vi.fn()} onSaved={onSaved} />);
  return { onSaved, view, user: userEvent.setup() };
}

describe("AgentProfileDialog", () => {
  it("starts a new profile from the default limits, with no saved key to keep or remove", () => {
    renderDialog(null);

    expect(screen.getByRole("heading", { name: "New agent profile" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("");
    const model = screen.getByRole("textbox", { name: "Model" });
    expect(model).toHaveValue("");
    expect(model).toHaveAttribute("placeholder", "openrouter/anthropic/claude-sonnet-4.5");
    expect(screen.getByRole("textbox", { name: "API base (optional)" })).toHaveAttribute(
      "placeholder",
      "Provider's own",
    );
    const key = screen.getByLabelText("Provider key");
    expect(key).toHaveAttribute("type", "password");
    expect(key).toHaveAccessibleDescription("It is never shown again once saved.");
    expect(screen.queryByRole("checkbox", { name: "Remove the saved key" })).not.toBeInTheDocument();
    expect(screen.getByRole("spinbutton", { name: "Time limit (seconds)" })).toHaveValue(600);
    expect(screen.getByRole("spinbutton", { name: "Commands" })).toHaveValue(20);
    expect(screen.getByRole("spinbutton", { name: "Tokens" })).toHaveValue(2000000);
    expect(screen.queryByText(/backend/i)).not.toBeInTheDocument();
  });

  it("sends a new profile with the defaults and no api_key", async () => {
    const { user, onSaved } = renderDialog(null);

    await user.type(screen.getByRole("textbox", { name: "Name" }), "Triage");
    await user.type(screen.getByRole("textbox", { name: "Model" }), "openai/qwen");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles", {
      method: "POST",
      body: { name: "Triage", model: "openai/qwen", api_base: "", system_instructions: "", ...DEFAULT_LIMITS },
    });
    expect(onSaved).toHaveBeenCalled();
  });

  it("sends a typed key with a new profile", async () => {
    const { user } = renderDialog(null);

    await user.type(screen.getByRole("textbox", { name: "Name" }), "Triage");
    await user.type(screen.getByRole("textbox", { name: "Model" }), "openai/qwen");
    await user.type(screen.getByLabelText("Provider key"), "sk-or-v1-first");
    await user.type(screen.getByRole("textbox", { name: "System instructions" }), "Be brief.");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles", {
      method: "POST",
      body: {
        name: "Triage",
        model: "openai/qwen",
        api_base: "",
        system_instructions: "Be brief.",
        ...DEFAULT_LIMITS,
        api_key: "sk-or-v1-first",
      },
    });
  });

  it("shows the saved profile but never its key", () => {
    renderDialog(TRIAGE);

    expect(screen.getByRole("heading", { name: "Edit Triage" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Triage");
    expect(screen.getByRole("textbox", { name: "System instructions" })).toHaveValue("Read first.");
    const key = screen.getByLabelText("Provider key");
    expect(key).toHaveValue("");
    expect(key).toHaveAttribute("placeholder", "Saved, type to replace");
    expect(screen.getByRole("checkbox", { name: "Remove the saved key" })).not.toBeChecked();
  });

  it("keeps the saved key when the field is empty", async () => {
    const { user, onSaved } = renderDialog(TRIAGE);

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles/p1", { method: "PUT", body: TRIAGE_BODY });
    expect(onSaved).toHaveBeenCalled();
  });

  it("removes the saved key", async () => {
    const { user } = renderDialog(TRIAGE);

    await user.click(screen.getByRole("checkbox", { name: "Remove the saved key" }));
    expect(screen.getByLabelText("Provider key")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles/p1", {
      method: "PUT",
      body: { ...TRIAGE_BODY, api_key: "" },
    });
  });

  it("sends null for a limit set to No limit", async () => {
    const { user } = renderDialog(TRIAGE);

    await user.click(screen.getByRole("checkbox", { name: "No time limit" }));
    const timeout = screen.getByRole("spinbutton", { name: "Time limit (seconds)" });
    expect(timeout).toHaveValue(null);
    expect(timeout).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: "No token limit" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles/p1", {
      method: "PUT",
      body: { ...TRIAGE_BODY, timeout_seconds: null, token_budget: null },
    });
  });

  it("shows a saved empty limit as No limit", () => {
    renderDialog({ ...TRIAGE, max_commands: null });

    expect(screen.getByRole("checkbox", { name: "No command limit" })).toBeChecked();
    expect(screen.getByRole("spinbutton", { name: "Commands" })).toHaveValue(null);
  });

  it("shows why a taken name was refused", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(409, "name_taken"));
    const { user, onSaved } = renderDialog(TRIAGE);

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText("Something with this name exists already. Choose another name."),
    ).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("starts again from the saved values when it opens again", async () => {
    const { user, view } = renderDialog(TRIAGE);
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Changed");
    await user.type(screen.getByLabelText("Provider key"), "sk-typed");

    view.rerender(<AgentProfileDialog profile={TRIAGE} open={false} onOpenChange={vi.fn()} onSaved={vi.fn()} />);
    view.rerender(<AgentProfileDialog profile={TRIAGE} open onOpenChange={vi.fn()} onSaved={vi.fn()} />);

    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Triage");
    expect(screen.getByLabelText("Provider key")).toHaveValue("");
  });
});
