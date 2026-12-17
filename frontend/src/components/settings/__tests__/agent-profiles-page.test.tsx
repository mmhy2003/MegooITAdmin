import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AgentProfilesPage } from "@/components/settings/agent-profiles-page";
import { type AcpAgents, type AgentProfile, type AgentProfileTest, DEFAULT_LIMITS } from "@/lib/agent-profiles";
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
  key_changed_at: new Date(Date.now() - 2 * 3600 * 1000).toISOString(),
  system_instructions: "Read first.",
  ...DEFAULT_LIMITS,
  groups_allowed: 5,
  groups_total: 5,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
};
const LOCAL: AgentProfile = {
  ...TRIAGE,
  id: "p2",
  name: "Local",
  model: "openai/qwen",
  api_base: "https://llm.internal.example/v1",
  key_set: false,
  key_changed_at: null,
  timeout_seconds: null,
  groups_allowed: 3,
};

const CODEX: AgentProfile = {
  ...TRIAGE,
  id: "p3",
  name: "Coder",
  backend: "acp",
  agent: "codex",
  model: "gpt-5",
  api_base: "https://api.openai.com/v1",
};
const HERMES: AgentProfile = { ...CODEX, id: "p4", name: "Helper", agent: "hermes" };

const AGENTS: AcpAgents = {
  sandboxes: true,
  agents: [
    {
      name: "codex",
      label: "Codex",
      api_family: "openai_responses",
      api_base_example: "https://api.openai.com/v1",
      version: "0.7.1",
    },
  ],
};

const PASSED: AgentProfileTest = { ok: true, ms: 812, reason: null };
const NO_TOOL: AgentProfileTest = { ok: false, ms: 640, reason: "no_tool_call" };

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function mockApi(profiles: AgentProfile[], test: () => Promise<unknown> = async () => PASSED) {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
    if (/^\/agent-profiles\/[^/]+\/test$/.test(path) && init?.method === "POST") return test();
    if (path === "/agent-profiles" && !init) return profiles;
    if (path === "/agent-profiles/agents" && !init) return AGENTS;
    throw new Error(`unexpected ${path}`);
  });
}

async function card() {
  return within(
    (await screen.findByRole("heading", { name: "Agent profiles" })).closest("[data-slot=card]") as HTMLElement,
  );
}

async function rowOf(name: string) {
  return within((await screen.findByText(name)).closest("tr") as HTMLElement);
}

describe("AgentProfilesPage", () => {
  it("lists each profile with its model, limits, groups and provider key", async () => {
    mockApi([TRIAGE, LOCAL]);
    render(<AgentProfilesPage />);

    const c = await card();
    expect(c.getByRole("button", { name: "New profile" })).toBeInTheDocument();
    expect(c.getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "Name",
      "Runs with",
      "Model",
      "Limits",
      "Groups",
      "Provider key",
      "Actions",
    ]);

    const triage = await rowOf("Triage");
    expect(triage.getByText("LiteLLM")).toBeInTheDocument();
    expect(triage.getByText("openrouter/anthropic/claude-sonnet-4.5")).toBeInTheDocument();
    expect(triage.getByText("600 s · 20 commands · 2,000,000 tokens")).toBeInTheDocument();
    expect(triage.getByText("All groups")).toBeInTheDocument();
    expect(triage.getByText("Saved, changed 2 hours ago")).toBeInTheDocument();
    expect(triage.getByRole("button", { name: "Test Triage" })).toBeInTheDocument();
    expect(triage.getByRole("button", { name: "Edit Triage" })).toBeInTheDocument();
    expect(triage.getByRole("button", { name: "Delete Triage" })).toBeInTheDocument();

    const local = await rowOf("Local");
    expect(local.getByText("https://llm.internal.example/v1")).toBeInTheDocument();
    expect(local.getByText("no time limit · 20 commands · 2,000,000 tokens")).toBeInTheDocument();
    expect(local.getByText("3 of 5 groups")).toBeInTheDocument();
    expect(local.getByText("None")).toBeInTheDocument();
  });

  it("shows an ACP profile's agent with the ACP badge, and gives it no Test", async () => {
    mockApi([TRIAGE, CODEX, HERMES]);
    render(<AgentProfilesPage />);

    const coder = await rowOf("Coder");
    expect(await coder.findByText("Codex")).toBeInTheDocument();
    expect(coder.getByText("ACP")).toHaveAttribute("data-slot", "badge");
    expect(coder.getByText("gpt-5")).toBeInTheDocument();
    expect(coder.queryByRole("button", { name: "Test Coder" })).not.toBeInTheDocument();
    expect(coder.getByRole("button", { name: "Edit Coder" })).toBeInTheDocument();

    // An agent missing from the agent list shows by its name.
    const helper = await rowOf("Helper");
    expect(helper.getByText("hermes")).toBeInTheDocument();
    expect(helper.getByText("ACP")).toBeInTheDocument();
    expect(helper.queryByRole("button", { name: "Test Helper" })).not.toBeInTheDocument();

    const triage = await rowOf("Triage");
    expect(triage.queryByText("ACP")).not.toBeInTheDocument();
    expect(triage.getByRole("button", { name: "Test Triage" })).toBeInTheDocument();
  });

  it("says ACP profiles have no Test", async () => {
    mockApi([TRIAGE, CODEX]);
    render(<AgentProfilesPage />);

    const c = await card();
    expect(
      await c.findByText(
        "ACP profiles have no Test: the first agent session shows a failure and its reason in the chat.",
      ),
    ).toBeInTheDocument();
  });

  it("shows the warning about the data an agent sends to its provider", async () => {
    mockApi([TRIAGE]);
    render(<AgentProfilesPage />);

    const c = await card();
    expect(
      await c.findByText(
        "Server data an agent reads is sent to its profile's provider. Limit each server group to the profiles you trust with its data in Server groups.",
      ),
    ).toBeInTheDocument();
  });

  it("says nobody can start an agent session when there is no profile", async () => {
    mockApi([]);
    render(<AgentProfilesPage />);

    const c = await card();
    expect(
      await c.findByText("No agent profile yet. Nobody can start an agent session until one exists."),
    ).toBeInTheDocument();
    expect(c.queryByRole("table")).not.toBeInTheDocument();
    expect(c.getByRole("button", { name: "New profile" })).toBeInTheDocument();
  });

  it("shows the time under the row after a passed Test", async () => {
    mockApi([TRIAGE, LOCAL]);
    render(<AgentProfilesPage />);
    const user = userEvent.setup();

    await user.click((await rowOf("Triage")).getByRole("button", { name: "Test Triage" }));

    const line = await screen.findByText("Answered in 812 ms: the model called the test tool.");
    expect(line).toHaveAttribute("aria-live", "polite");
    expect(line).not.toHaveClass("text-pink-ink");
    expect(line.closest("tr")?.previousElementSibling).toHaveTextContent("Triage");
    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith("/agent-profiles/p1/test", { method: "POST" });
  });

  it("says the model cannot work as an agent when it called no tool", async () => {
    mockApi([TRIAGE], async () => NO_TOOL);
    render(<AgentProfilesPage />);
    const user = userEvent.setup();

    await user.click((await rowOf("Triage")).getByRole("button", { name: "Test Triage" }));

    const line = await screen.findByText(
      "The model answered without calling the test tool: it cannot work as an agent.",
    );
    expect(line).toHaveAttribute("aria-live", "polite");
    expect(line).toHaveClass("text-pink-ink");
  });

  it("shows the error's message when the Test is refused", async () => {
    mockApi([TRIAGE], async () => {
      throw new ApiError(404, "not_found");
    });
    render(<AgentProfilesPage />);
    const user = userEvent.setup();

    await user.click((await rowOf("Triage")).getByRole("button", { name: "Test Triage" }));

    expect(await screen.findByText("It does not exist, or you cannot see it.")).toHaveAttribute(
      "aria-live",
      "polite",
    );
  });

  it("opens an empty profile dialog from New profile, and reloads after the save", async () => {
    mockApi([TRIAGE]);
    render(<AgentProfilesPage />);
    const user = userEvent.setup();

    await user.click((await card()).getByRole("button", { name: "New profile" }));

    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByRole("heading", { name: "New agent profile" })).toBeInTheDocument();
    expect(dialog.getByRole("textbox", { name: "Name" })).toHaveValue("");

    vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
      if (path === "/agent-profiles" && init?.method === "POST") return LOCAL;
      if (path === "/agent-profiles" && !init) return [TRIAGE, LOCAL];
      throw new Error(`unexpected ${path}`);
    });
    await user.type(dialog.getByRole("textbox", { name: "Name" }), "Local");
    await user.type(dialog.getByRole("textbox", { name: "Model" }), "openai/qwen");
    await user.click(dialog.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Local")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens the profile's dialog from Edit", async () => {
    mockApi([TRIAGE]);
    render(<AgentProfilesPage />);
    const user = userEvent.setup();

    await user.click((await rowOf("Triage")).getByRole("button", { name: "Edit Triage" }));

    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByRole("heading", { name: "Edit Triage" })).toBeInTheDocument();
    expect(dialog.getByRole("textbox", { name: "Name" })).toHaveValue("Triage");
  });

  it("opens the delete dialog from Delete, and reloads after the delete", async () => {
    mockApi([TRIAGE, LOCAL]);
    render(<AgentProfilesPage />);
    const user = userEvent.setup();

    await user.click((await rowOf("Local")).getByRole("button", { name: "Delete Local" }));

    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByRole("heading", { name: "Delete Local?" })).toBeInTheDocument();

    vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string }) => {
      if (path === "/agent-profiles/p2" && init?.method === "DELETE") return undefined;
      if (path === "/agent-profiles" && !init) return [TRIAGE];
      throw new Error(`unexpected ${path}`);
    });
    await user.click(dialog.getByRole("button", { name: "Delete profile" }));

    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith("/agent-profiles/p2", { method: "DELETE" });
    await vi.waitFor(() => expect(screen.queryByText("Local")).not.toBeInTheDocument());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows the error when the list cannot be read", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(403, "forbidden"));
    render(<AgentProfilesPage />);

    expect(await screen.findByText("You do not have the rights to do this.")).toBeInTheDocument();
  });
});
