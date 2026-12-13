import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FindingsPanel } from "@/components/assistant/findings-panel";
import { apiFetch } from "@/lib/api";
import type { Finding } from "@/lib/assistant/api";
import type { Secret } from "@/lib/secrets";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const TOKEN = "ghp_abcdefghijklmnopqrst";
const TEXT = `use ${TOKEN} and password=hunter2hunter2`;
const FINDINGS: Finding[] = [
  { kind: "token", start: 4, end: 4 + TOKEN.length },
  { kind: "assignment", start: 33, end: 56 },
];
const SECRET: Secret = {
  id: "sec-1",
  name: "github-token",
  group_id: "g1",
  group_name: "Web",
  type: "api_token",
  description: null,
  env_var: null,
  rotate_by: null,
  value_set_at: "2026-12-13T10:00:00Z",
  created_at: "2026-12-13T10:00:00Z",
  updated_at: "2026-12-13T10:00:00Z",
  server_ids: [],
  last_used_at: null,
};

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(SECRET);
});

function renderPanel(canStore: boolean) {
  const onStored = vi.fn();
  const onRemove = vi.fn();
  const onOverride = vi.fn();
  render(
    <FindingsPanel
      text={TEXT}
      findings={FINDINGS}
      canStore={canStore}
      dialog={{ groups: [{ id: "g1", name: "Web" }], platform: false, servers: [] }}
      onStored={onStored}
      onRemove={onRemove}
      onOverride={onOverride}
    />,
  );
  return { onStored, onRemove, onOverride, user: userEvent.setup() };
}

describe("FindingsPanel", () => {
  it("shows each finding's label and masked preview, never the whole value", () => {
    renderPanel(true);
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("Token");
    expect(items[0]).toHaveTextContent("ghp_•••••••• (24 characters)");
    expect(items[1]).toHaveTextContent("Password or key assignment");
    expect(items[1]).toHaveTextContent("pass•••••••• (23 characters)");
    expect(screen.queryByText(new RegExp(TOKEN))).not.toBeInTheDocument();
    expect(screen.queryByText(/hunter2hunter2/)).not.toBeInTheDocument();
  });

  it("stores a finding in the vault with its value and a guessed type", async () => {
    const { user, onStored } = renderPanel(true);
    const first = screen.getAllByRole("listitem")[0];

    await user.click(within(first).getByRole("button", { name: "Store in vault" }));

    expect(screen.getByRole("heading", { name: "New secret" })).toBeInTheDocument();
    expect(screen.getByLabelText("Value")).toHaveValue(TOKEN);
    expect(screen.getByRole("combobox", { name: "Type" })).toHaveTextContent("API token");

    await user.click(screen.getByRole("textbox", { name: "Name" }));
    await user.paste("github-token");
    await user.click(screen.getByRole("button", { name: "Create secret" }));

    expect(apiFetch).toHaveBeenCalledWith("/secrets", {
      method: "POST",
      body: expect.objectContaining({ name: "github-token", value: TOKEN, type: "api_token" }),
    });
    expect(onStored).toHaveBeenCalledWith(0, "github-token");
    expect(screen.queryByRole("heading", { name: "New secret" })).not.toBeInTheDocument();
  });

  it("removes a finding", async () => {
    const { user, onRemove } = renderPanel(true);
    await user.click(within(screen.getAllByRole("listitem")[1]).getByRole("button", { name: "Remove" }));
    expect(onRemove).toHaveBeenCalledWith(1);
  });

  it("offers only Remove to a person who cannot store secrets", () => {
    renderPanel(false);
    const item = screen.getAllByRole("listitem")[0];
    expect(within(item).getByRole("button", { name: "Remove" })).toBeInTheDocument();
    expect(within(item).queryByRole("button", { name: "Store in vault" })).not.toBeInTheDocument();
    expect(within(item).getByText("Ask an admin to store it")).toBeInTheDocument();
  });

  it("sends anyway when the person says these are not secrets", async () => {
    const { user, onOverride } = renderPanel(false);
    await user.click(screen.getByRole("button", { name: "Send anyway, these are not secrets" }));
    expect(onOverride).toHaveBeenCalled();
  });
});
