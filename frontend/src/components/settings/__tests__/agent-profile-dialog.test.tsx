import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AgentProfileDialog } from "@/components/settings/agent-profile-dialog";
import { type AcpAgents, type AgentProfile, DEFAULT_LIMITS } from "@/lib/agent-profiles";
import { ApiError, apiFetch } from "@/lib/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const TRIAGE: AgentProfile = {
  id: "p1",
  name: "Triage",
  backend: "litellm",
  agent: null,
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
  backend: "litellm",
  agent: null,
  model: "openrouter/anthropic/claude-sonnet-4.5",
  api_base: "https://llm.internal.example/v1",
  system_instructions: "Read first.",
  timeout_seconds: 300,
  max_commands: 10,
  token_budget: 500000,
};

const AGENTS: AcpAgents = {
  sandboxes: true,
  agents: [
    {
      name: "claude-code",
      label: "Claude Code",
      api_family: "anthropic_messages",
      api_base_example: "https://api.anthropic.com",
      version: "0.118.1",
    },
    {
      name: "codex",
      label: "Codex",
      api_family: "openai_responses",
      api_base_example: "https://api.openai.com/v1",
      version: "2.16.1",
    },
    {
      name: "omp",
      label: "omp",
      api_family: "openai_chat",
      api_base_example: "https://openrouter.ai/api/v1",
      version: "19.7.0",
    },
  ],
};
const BUILDER: AgentProfile = {
  ...TRIAGE,
  id: "p2",
  name: "Builder",
  backend: "acp",
  agent: "codex",
  model: "gpt-5",
  api_base: "https://api.openai.com/v1",
};

/** Answers the agents route with `agents` and anything else with the saved profile. */
function answer(agents: AcpAgents) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) =>
    path === "/agent-profiles/agents" ? agents : TRIAGE,
  );
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  answer(AGENTS);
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
      body: {
        name: "Triage",
        backend: "litellm",
        agent: null,
        model: "openai/qwen",
        api_base: "",
        system_instructions: "",
        ...DEFAULT_LIMITS,
      },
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
        backend: "litellm",
        agent: null,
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

  it("runs a new profile with LiteLLM unless the ACP agent is picked", async () => {
    renderDialog(null);

    const litellm = screen.getByRole("radio", { name: "LiteLLM agent" });
    expect(litellm).toBeChecked();
    expect(litellm).toHaveAccessibleDescription("LiteLLM calls the model with the gateway's tools.");
    expect(screen.getByRole("radio", { name: "ACP agent" })).toHaveAccessibleDescription(
      "An agent product runs in a sandbox and reaches the gateway's tools over MCP.",
    );
    expect(screen.queryByRole("combobox", { name: "Agent" })).not.toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles/agents");
  });

  it("asks an ACP profile for its agent, its API base and a provider key", async () => {
    const { user } = renderDialog(null);

    await user.click(screen.getByRole("radio", { name: "ACP agent" }));

    const agent = screen.getByRole("combobox", { name: "Agent" });
    expect(agent).toHaveTextContent("Claude Code");
    expect(agent).toHaveAccessibleDescription("Speaks Anthropic Messages · pinned 0.118.1");
    const model = screen.getByRole("textbox", { name: "Model" });
    expect(model).toHaveAttribute("placeholder", "claude-sonnet-4-5");
    expect(model).toHaveAccessibleDescription("The provider's own model name.");
    const apiBase = screen.getByRole("textbox", { name: "API base" });
    expect(apiBase).toBeRequired();
    expect(apiBase).toHaveAttribute("placeholder", "https://api.anthropic.com");
    expect(apiBase).toHaveAccessibleDescription("The relay adds the agent's own path to this address.");
    expect(screen.getByLabelText("Provider key")).toBeRequired();
    expect(
      screen.getByText(
        "The platform counts this profile's limits: the gateway its commands, the model relay its tokens.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "The agent's own tools stay on, its web search included: a search runs at the provider, outside the sandbox.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Sandboxes are off/)).not.toBeInTheDocument();
    expect(screen.queryByText(/backend/i)).not.toBeInTheDocument();
  });

  it("shows each agent's API family, pin and examples", async () => {
    const { user } = renderDialog(null);
    await user.click(screen.getByRole("radio", { name: "ACP agent" }));

    await user.click(screen.getByRole("combobox", { name: "Agent" }));
    await user.click(screen.getByRole("option", { name: "Codex" }));

    expect(screen.getByRole("combobox", { name: "Agent" })).toHaveAccessibleDescription(
      "Speaks OpenAI Responses · pinned 2.16.1",
    );
    expect(screen.getByRole("textbox", { name: "Model" })).toHaveAttribute("placeholder", "gpt-5");
    expect(screen.getByRole("textbox", { name: "API base" })).toHaveAttribute(
      "placeholder",
      "https://api.openai.com/v1",
    );

    await user.click(screen.getByRole("combobox", { name: "Agent" }));
    await user.click(screen.getByRole("option", { name: "omp" }));

    expect(screen.getByRole("combobox", { name: "Agent" })).toHaveAccessibleDescription(
      "Speaks OpenAI Chat Completions · pinned 19.7.0",
    );
    expect(screen.getByRole("textbox", { name: "Model" })).toHaveAttribute("placeholder", "openai/gpt-5");
  });

  it("warns that sessions fail while sandboxes are off", async () => {
    answer({ ...AGENTS, sandboxes: false });
    const { user } = renderDialog(null);
    await user.click(screen.getByRole("radio", { name: "ACP agent" }));

    expect(
      await screen.findByText(
        "Sandboxes are off on this instance: a session with this profile fails until .env has SANDBOXES=on. " +
          "You can still save it.",
      ),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "LiteLLM agent" }));
    expect(screen.queryByText(/Sandboxes are off/)).not.toBeInTheDocument();
  });

  it("sends a new ACP profile with its agent", async () => {
    const { user, onSaved } = renderDialog(null);

    await user.type(screen.getByRole("textbox", { name: "Name" }), "Builder");
    await user.click(screen.getByRole("radio", { name: "ACP agent" }));
    await user.click(screen.getByRole("combobox", { name: "Agent" }));
    await user.click(screen.getByRole("option", { name: "Codex" }));
    await user.type(screen.getByRole("textbox", { name: "Model" }), "gpt-5");
    await user.type(screen.getByRole("textbox", { name: "API base" }), "https://api.openai.com/v1");
    await user.type(screen.getByLabelText("Provider key"), "sk-proj-first");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles", {
      method: "POST",
      body: {
        name: "Builder",
        backend: "acp",
        agent: "codex",
        model: "gpt-5",
        api_base: "https://api.openai.com/v1",
        system_instructions: "",
        ...DEFAULT_LIMITS,
        api_key: "sk-proj-first",
      },
    });
    expect(onSaved).toHaveBeenCalled();
  });

  it("keeps what a saved ACP profile runs with, and its key", async () => {
    const { user } = renderDialog(BUILDER);

    expect(screen.getByRole("radio", { name: "ACP agent" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "ACP agent" })).toBeDisabled();
    expect(screen.getByRole("radio", { name: "LiteLLM agent" })).toBeDisabled();
    expect(await screen.findByRole("combobox", { name: "Agent" })).toHaveTextContent("Codex");
    expect(screen.getByLabelText("Provider key")).not.toBeRequired();
    expect(screen.queryByRole("checkbox", { name: "Remove the saved key" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/agent-profiles/p2", {
      method: "PUT",
      body: {
        ...TRIAGE_BODY,
        name: "Builder",
        backend: "acp",
        agent: "codex",
        model: "gpt-5",
        api_base: "https://api.openai.com/v1",
      },
    });
  });

  it("keeps what a saved LiteLLM profile runs with", () => {
    renderDialog(TRIAGE);

    expect(screen.getByRole("radio", { name: "LiteLLM agent" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "ACP agent" })).toBeDisabled();
  });
});
