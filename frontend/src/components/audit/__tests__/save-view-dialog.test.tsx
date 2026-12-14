import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SaveViewDialog } from "@/components/audit/save-view-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { SavedView, SavedViewBody } from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const SHOWN: Pick<SavedViewBody, "view" | "filters"> = { view: "ai", filters: { range: "1h", risk: "change" } };
const VIEW: SavedView = {
  id: "v1",
  name: "Risky changes",
  shared: false,
  owner_name: "Ada",
  is_mine: true,
  can_edit: true,
  view: "timeline",
  filters: { range: "7d", risk: "destructive" },
  updated_at: "2026-12-01T10:00:00Z",
};
const HINT = "Everyone who opens the Audit page sees it, and each still sees only the events they may see.";

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function renderDialog(view: SavedView | null = null) {
  const onSaved = vi.fn();
  render(<SaveViewDialog view={view} shown={SHOWN} open onOpenChange={vi.fn()} onSaved={onSaved} />);
  return { onSaved, user: userEvent.setup() };
}

describe("SaveViewDialog", () => {
  it("saves the filters shown as a new view", async () => {
    const saved = { ...VIEW, id: "v9", name: "Agent changes" };
    vi.mocked(apiFetch).mockResolvedValue(saved);
    const { user, onSaved } = renderDialog();

    expect(screen.getByRole("heading", { name: "Save as a new view" })).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Name" }), "  Agent changes ");
    const shared = screen.getByRole("checkbox", { name: "Shared" });
    expect(shared).toHaveAccessibleDescription(HINT);
    await user.click(shared);
    await user.click(screen.getByRole("button", { name: "Save view" }));

    expect(apiFetch).toHaveBeenCalledWith("/audit/views", {
      body: { name: "Agent changes", shared: true, view: "ai", filters: { range: "1h", risk: "change" } },
    });
    expect(onSaved).toHaveBeenCalledWith(saved);
  });

  it("renames or shares a view with what it saved, not the filters shown", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ ...VIEW, name: "Destructive", shared: true });
    const { user, onSaved } = renderDialog(VIEW);

    expect(screen.getByRole("heading", { name: "Rename or share Risky changes" })).toBeInTheDocument();
    const name = screen.getByRole("textbox", { name: "Name" });
    expect(name).toHaveValue("Risky changes");
    expect(screen.getByRole("checkbox", { name: "Shared" })).not.toBeChecked();
    await user.clear(name);
    await user.type(name, "Destructive");
    await user.click(screen.getByRole("checkbox", { name: "Shared" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/audit/views/v1", {
      method: "PUT",
      body: { name: "Destructive", shared: true, view: "timeline", filters: { range: "7d", risk: "destructive" } },
    });
    expect(onSaved).toHaveBeenCalled();
  });

  it("refuses a name over 80 characters without asking the server", async () => {
    const { user, onSaved } = renderDialog();
    await user.type(screen.getByRole("textbox", { name: "Name" }), "x".repeat(81));
    await user.click(screen.getByRole("button", { name: "Save view" }));

    expect(screen.getByRole("alert")).toHaveTextContent("A name has at most 80 characters.");
    expect(apiFetch).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("refuses a name of spaces only without asking the server", async () => {
    const { user, onSaved } = renderDialog();
    await user.type(screen.getByRole("textbox", { name: "Name" }), "   ");
    await user.click(screen.getByRole("button", { name: "Save view" }));

    expect(screen.getByRole("alert")).toHaveTextContent("Give the view a name.");
    expect(apiFetch).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it.each(["view_name_taken", "too_many_views", "no_change"])("says why the server refused: %s", async (reason) => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(409, reason));
    const { user, onSaved } = renderDialog();
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Agent changes");
    await user.click(screen.getByRole("button", { name: "Save view" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(messageFor(reason));
    expect(onSaved).not.toHaveBeenCalled();
  });
});
