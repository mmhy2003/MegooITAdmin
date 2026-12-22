import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DeleteEntryDialog } from "@/components/kb/delete-entry-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { KbEntry } from "@/lib/kb/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));

const ENTRY = { id: "e1", title: "Nginx restarts after a reload", current_version: 3 } as KbEntry;

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

describe("DeleteEntryDialog", () => {
  it("names the entry and its number of versions, then deletes it", async () => {
    vi.mocked(apiFetch).mockResolvedValue(undefined);
    const onDeleted = vi.fn();
    const user = userEvent.setup();
    render(<DeleteEntryDialog entry={ENTRY} open onOpenChange={vi.fn()} onDeleted={onDeleted} />);

    expect(
      screen.getByRole("heading", { name: 'Delete "Nginx restarts after a reload" and its 3 versions for good?' }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(apiFetch).toHaveBeenCalledWith("/kb/entries/e1", { method: "DELETE" });
    expect(onDeleted).toHaveBeenCalledOnce();
  });

  it("says one version for an entry that has only one", () => {
    render(<DeleteEntryDialog entry={{ ...ENTRY, current_version: 1 }} open onOpenChange={vi.fn()} onDeleted={vi.fn()} />);

    expect(screen.getByRole("heading", { name: /and its 1 version for good\?/ })).toBeInTheDocument();
  });

  it("shows a refusal and stays open", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    const onDeleted = vi.fn();
    const user = userEvent.setup();
    render(<DeleteEntryDialog entry={ENTRY} open onOpenChange={vi.fn()} onDeleted={onDeleted} />);

    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(await screen.findByText("It does not exist, or you cannot see it.")).toBeInTheDocument();
    expect(onDeleted).not.toHaveBeenCalled();
  });
});
