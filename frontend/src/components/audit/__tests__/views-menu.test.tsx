import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SavedViewsMenu, ViewsMenu } from "@/components/audit/views-menu";
import { ApiError } from "@/lib/api";
import type { SavedView, SavedViewBody } from "@/lib/audit/api";
import { type AuditFilters, filtersFrom } from "@/lib/audit/filters";
import { messageFor } from "@/lib/auth/messages";

const api = vi.hoisted(() => ({
  listSavedViews: vi.fn<() => Promise<SavedView[]>>(),
  createSavedView: vi.fn<(body: SavedViewBody) => Promise<SavedView>>(),
  updateSavedView: vi.fn<(id: string, body: SavedViewBody) => Promise<SavedView>>(),
  deleteSavedView: vi.fn<(id: string) => Promise<void>>(),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));

function view(id: string, name: string, extra: Partial<SavedView> = {}): SavedView {
  return {
    id,
    name,
    shared: false,
    owner_name: "Ada",
    is_mine: true,
    can_edit: true,
    view: "timeline",
    filters: { range: "7d", risk: "destructive" },
    updated_at: "2026-12-01T10:00:00Z",
    ...extra,
  };
}

const MINE = view("v1", "Risky changes");
const THEIRS = view("v2", "Night approvals", {
  shared: true,
  owner_name: "Grace",
  is_mine: false,
  can_edit: false,
  view: "approvals",
  filters: { range: "custom", since: "2026-12-01T00:00:00.000Z", until: "2026-12-02T00:00:00.000Z" },
});

describe("ViewsMenu", () => {
  function renderMenu(props: Partial<Parameters<typeof ViewsMenu>[0]> = {}) {
    const handlers = { onOpen: vi.fn(), onSave: vi.fn(), onSaveAs: vi.fn(), onEdit: vi.fn(), onDelete: vi.fn() };
    render(<ViewsMenu views={[MINE, THEIRS]} current={null} changed={false} {...handlers} {...props} />);
    return { ...handlers, user: userEvent.setup() };
  }

  async function open(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button", { name: "Views" }));
    return (await screen.findAllByRole("menuitem")).map((item) => item.textContent);
  }

  it("lists the person's views and the shared ones, with the owner's name", async () => {
    const { user } = renderMenu();
    await open(user);
    expect(screen.getByText("My views")).toBeInTheDocument();
    expect(screen.getByText("Shared views")).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Risky changes" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Night approvals Grace" })).toBeInTheDocument();
  });

  it("opens the view chosen", async () => {
    const { user, onOpen } = renderMenu();
    await open(user);
    await user.click(screen.getByRole("menuitem", { name: "Night approvals Grace" }));
    expect(onOpen).toHaveBeenCalledWith(THEIRS);
  });

  it("says when the views could not be read, and when there are none", async () => {
    const { user } = renderMenu({ views: [], failed: true });
    await user.click(screen.getByRole("button", { name: "Views" }));
    expect(await screen.findByText("The saved views could not be read.")).toBeInTheDocument();
  });

  it("offers only to save as a new view without a current view", async () => {
    const { user, onSaveAs } = renderMenu();
    const items = await open(user);
    expect(items).not.toContain("Save");
    expect(items).not.toContain("Rename or share…");
    expect(items).not.toContain("Delete…");
    await user.click(screen.getByRole("menuitem", { name: "Save as a new view" }));
    expect(onSaveAs).toHaveBeenCalled();
  });

  it("offers Save only once a view the person may change differs from what is saved", async () => {
    const { user, onSave } = renderMenu({ current: MINE, changed: true });
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(await screen.findByRole("menuitem", { name: "Save" }));
    expect(onSave).toHaveBeenCalled();
  });

  it("does not offer Save for an unchanged view", async () => {
    const { user } = renderMenu({ current: MINE });
    const items = await open(user);
    expect(items).not.toContain("Save");
    expect(items).toContain("Save as a new view");
  });

  it("offers to rename, share and delete a view the person may change", async () => {
    const { user, onEdit, onDelete } = renderMenu({ current: MINE });
    await open(user);
    await user.click(screen.getByRole("menuitem", { name: "Rename or share…" }));
    expect(onEdit).toHaveBeenCalled();
    await open(user);
    await user.click(screen.getByRole("menuitem", { name: "Delete…" }));
    expect(onDelete).toHaveBeenCalled();
  });

  it("offers only to save as a new view for a view the person may not change", async () => {
    const { user } = renderMenu({ current: THEIRS, changed: true });
    const items = await open(user);
    expect(items).not.toContain("Save");
    expect(items).not.toContain("Rename or share…");
    expect(items).not.toContain("Delete…");
    expect(items).toContain("Save as a new view");
  });
});

describe("SavedViewsMenu", () => {
  let replace: ReturnType<typeof vi.fn>;

  function address(search: string) {
    vi.mocked(useSearchParams).mockReturnValue(
      new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
    );
    return filtersFrom(new URLSearchParams(search));
  }

  function renderSaved(kind: SavedViewBody["view"], filters: AuditFilters) {
    render(<SavedViewsMenu view={kind} filters={filters} />);
    return userEvent.setup();
  }

  beforeEach(() => {
    replace = vi.fn();
    vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
      typeof useRouter
    >);
    api.listSavedViews.mockReset().mockResolvedValue([MINE, THEIRS]);
    api.createSavedView.mockReset();
    api.updateSavedView.mockReset();
    api.deleteSavedView.mockReset();
  });

  it("reads the saved views once", async () => {
    const user = renderSaved("timeline", address("view=timeline"));
    await user.click(screen.getByRole("button", { name: "Views" }));
    expect(await screen.findByRole("menuitem", { name: "Risky changes" })).toBeInTheDocument();
    expect(api.listSavedViews).toHaveBeenCalledTimes(1);
  });

  it("opens a view with its kind, its id and its filters in the address", async () => {
    const user = renderSaved("timeline", address("view=timeline&risk=change"));
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(await screen.findByRole("menuitem", { name: "Night approvals Grace" }));
    const since = "2026-12-01T00%3A00%3A00.000Z";
    const until = "2026-12-02T00%3A00%3A00.000Z";
    expect(replace).toHaveBeenCalledWith(`/audit?view=approvals&saved=v2&range=custom&since=${since}&until=${until}`, {
      scroll: false,
    });
  });

  it("shows the open view's name, and Changed once the filters differ from it", async () => {
    const { rerender } = render(
      <SavedViewsMenu view="timeline" filters={address("view=timeline&saved=v1&risk=destructive")} />,
    );
    expect(await screen.findByText("Risky changes")).toBeInTheDocument();
    expect(screen.queryByText("Changed")).not.toBeInTheDocument();
    rerender(<SavedViewsMenu view="timeline" filters={address("view=timeline&saved=v1&risk=change")} />);
    expect(screen.getByText("Changed")).toBeInTheDocument();
  });

  it("drops a saved id that is not in the list from the address", async () => {
    renderSaved("timeline", address("view=timeline&saved=gone&risk=change"));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/audit?view=timeline&risk=change", { scroll: false }));
    expect(replace).toHaveBeenCalledTimes(1);
  });

  it("saves the open view with the filters shown, keeping its id in the address", async () => {
    api.updateSavedView.mockResolvedValue({ ...MINE, filters: { range: "7d", risk: "change" } });
    const user = renderSaved("timeline", address("view=timeline&saved=v1&risk=change"));
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(await screen.findByRole("menuitem", { name: "Save" }));
    expect(api.updateSavedView).toHaveBeenCalledWith("v1", {
      name: "Risky changes",
      shared: false,
      view: "timeline",
      filters: { range: "7d", risk: "change" },
    });
    await waitFor(() => expect(screen.queryByText("Changed")).not.toBeInTheDocument());
    expect(replace).not.toHaveBeenCalled();
  });

  it("says why Save was refused", async () => {
    api.updateSavedView.mockRejectedValue(new ApiError(409, "no_change"));
    const user = renderSaved("timeline", address("view=timeline&saved=v1&risk=change"));
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(await screen.findByRole("menuitem", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(messageFor("no_change"));
  });

  it("saves as a new view: a relative range without instants, and the new id in the address", async () => {
    const created = view("v9", "Last hour", { filters: { range: "1h" } });
    api.createSavedView.mockResolvedValue(created);
    const user = renderSaved("human", address("view=human&range=1h&since=2026-12-01T00:00:00Z&outcome=ran"));
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(await screen.findByRole("menuitem", { name: "Save as a new view" }));
    await user.type(await screen.findByRole("textbox", { name: "Name" }), "Last hour");
    await user.click(screen.getByRole("button", { name: "Save view" }));
    expect(api.createSavedView).toHaveBeenCalledWith({
      name: "Last hour",
      shared: false,
      view: "human",
      filters: { range: "1h" },
    });
    await waitFor(() =>
      expect(replace).toHaveBeenCalledWith(
        "/audit?view=human&range=1h&since=2026-12-01T00%3A00%3A00Z&outcome=ran&saved=v9",
        { scroll: false },
      ),
    );
  });

  it("keeps the outcome when saving from the Approvals view", async () => {
    api.createSavedView.mockResolvedValue(view("v9", "Ran"));
    const user = renderSaved("approvals", address("view=approvals&outcome=ran"));
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(await screen.findByRole("menuitem", { name: "Save as a new view" }));
    await user.type(await screen.findByRole("textbox", { name: "Name" }), "Ran");
    await user.click(screen.getByRole("button", { name: "Save view" }));
    expect(api.createSavedView).toHaveBeenCalledWith({
      name: "Ran",
      shared: false,
      view: "approvals",
      filters: { range: "7d", outcome: "ran" },
    });
  });

  it("deletes the open view once confirmed and drops it from the address", async () => {
    api.deleteSavedView.mockResolvedValue(undefined);
    const user = renderSaved("timeline", address("view=timeline&saved=v1&risk=destructive"));
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete…" }));
    expect(api.deleteSavedView).not.toHaveBeenCalled();
    await user.click(await screen.findByRole("button", { name: "Delete view" }));
    expect(api.deleteSavedView).toHaveBeenCalledWith("v1");
    await waitFor(() =>
      expect(replace).toHaveBeenCalledWith("/audit?view=timeline&risk=destructive", { scroll: false }),
    );
  });
});
