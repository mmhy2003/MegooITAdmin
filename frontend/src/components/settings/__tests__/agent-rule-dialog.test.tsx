import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AgentRuleDialog } from "@/components/settings/agent-rule-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { GroupRule } from "@/lib/agent-profiles";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const GROUP = { id: "g-production", name: "production" };
const PATH = "/server-groups/g-production/agent-profiles";
const SONNET = { id: "p-sonnet", name: "Sonnet", model: "openrouter/anthropic/claude-sonnet-4.5", allowed: true };
const LOCAL = { id: "p-local", name: "Local", model: "ollama/qwen3", allowed: true };
const SAVED: GroupRule = { rule: "all", profiles: [LOCAL, SONNET] };

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function mockApi(put: (body: unknown) => Promise<unknown> = async () => SAVED, saved: GroupRule = SAVED) {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string; body?: unknown }) => {
    if (path !== PATH) throw new Error(`unexpected ${path}`);
    return init?.method === "PUT" ? put(init.body) : saved;
  });
}

function renderDialog() {
  const onOpenChange = vi.fn();
  render(<AgentRuleDialog group={GROUP} open onOpenChange={onOpenChange} />);
  return { user: userEvent.setup(), onOpenChange };
}

describe("AgentRuleDialog", () => {
  it("loads and shows the group's rule, each profile with its model", async () => {
    mockApi(undefined, { rule: "listed", profiles: [LOCAL, { ...SONNET, allowed: false }] });
    renderDialog();

    expect(screen.getByRole("heading", { name: "Agent profiles of production" })).toBeInTheDocument();
    expect(await screen.findByRole("radio", { name: "Only these" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Every agent profile" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Local/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Sonnet/ })).not.toBeChecked();
    expect(screen.getByText("ollama/qwen3")).toBeInTheDocument();
    expect(screen.getByText(/A new agent profile is not allowed in this group until it is ticked/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(apiFetch).toHaveBeenCalledWith(PATH);
  });

  it("disables the checkboxes under Every agent profile", async () => {
    mockApi();
    const { user } = renderDialog();

    expect(await screen.findByRole("radio", { name: "Every agent profile" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Local/ })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: /Sonnet/ })).toBeDisabled();
    await user.click(screen.getByRole("radio", { name: "Only these" }));
    expect(screen.getByRole("checkbox", { name: /Local/ })).toBeEnabled();
  });

  it("sends the ticked IDs under Only these and closes", async () => {
    mockApi();
    const { user, onOpenChange } = renderDialog();

    await user.click(await screen.findByRole("radio", { name: "Only these" }));
    await user.click(screen.getByRole("checkbox", { name: /Local/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(apiFetch).toHaveBeenCalledWith(PATH, { method: "PUT", body: { rule: "listed", profile_ids: ["p-sonnet"] } });
  });

  it("sends no IDs under Every agent profile", async () => {
    mockApi(undefined, { rule: "listed", profiles: [LOCAL, { ...SONNET, allowed: false }] });
    const { user, onOpenChange } = renderDialog();

    await user.click(await screen.findByRole("radio", { name: "Every agent profile" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(apiFetch).toHaveBeenCalledWith(PATH, { method: "PUT", body: { rule: "all", profile_ids: [] } });
  });

  it("says nothing has changed when the server finds no change, and stays open", async () => {
    mockApi(async () => {
      throw new ApiError(409, "no_change");
    });
    const { user, onOpenChange } = renderDialog();

    await user.click(await screen.findByRole("radio", { name: "Only these" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Nothing has changed.");
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("points to the Agent profiles tab when there is no profile", async () => {
    mockApi(undefined, { rule: "all", profiles: [] });
    renderDialog();

    expect(await screen.findByRole("link", { name: "Agent profiles" })).toHaveAttribute(
      "href",
      "/settings/agent-profiles",
    );
    expect(screen.getByText(/There is no agent profile yet/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("shows an error when the rule cannot be read", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    renderDialog();

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  });
});
