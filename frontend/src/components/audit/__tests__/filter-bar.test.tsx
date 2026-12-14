import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { FilterBar } from "@/components/audit/filter-bar";
import type { AuditOptions } from "@/lib/audit/api";
import { type AuditFilters, DEFAULT_FILTERS } from "@/lib/audit/filters";

const OPTIONS: AuditOptions = {
  people: [{ id: "u-ada", name: "Ada Admin" }],
  profiles: ["Disk helper"],
  models: ["claude-opus-5-5"],
  systems: ["collector"],
  categories: [{ key: "remote_session", label: "Remote sessions" }],
  actions: ["remote_session.started"],
  servers: [{ id: "srv-db", name: "db-01", group_id: "g-prod" }],
  groups: [{ id: "g-prod", name: "production" }],
  tags: ["linux"],
};

function renderBar(filters: Partial<AuditFilters> = {}, fixed: Partial<AuditFilters> = {}) {
  const onChange = vi.fn();
  const onRefresh = vi.fn();
  render(
    <FilterBar
      filters={{ ...DEFAULT_FILTERS, ...filters }}
      options={OPTIONS}
      fixed={fixed}
      onChange={onChange}
      onRefresh={onRefresh}
    />,
  );
  return { onChange, onRefresh };
}

async function choose(select: string, option: string) {
  await userEvent.click(screen.getByRole("combobox", { name: select }));
  await userEvent.click(await screen.findByRole("option", { name: option }));
}

describe("FilterBar", () => {
  it("shows the range and six filters", () => {
    renderBar();
    for (const name of ["Range", "Actor type", "Actor", "Category", "Server", "Result", "Risk"]) {
      expect(screen.getByRole("combobox", { name })).toBeInTheDocument();
    }
    expect(screen.getByRole("combobox", { name: "Range" })).toHaveTextContent("Last 7 days");
  });

  it("applies the search text on Enter", async () => {
    const { onChange } = renderBar();
    await userEvent.type(screen.getByRole("searchbox", { name: "Search" }), "df -h");
    expect(onChange).not.toHaveBeenCalled();
    await userEvent.keyboard("{Enter}");
    expect(onChange).toHaveBeenCalledWith({ ...DEFAULT_FILTERS, q: "df -h" });
  });

  it("sets a filter from its select", async () => {
    const { onChange } = renderBar();
    await choose("Risk", "Destructive");
    expect(onChange).toHaveBeenCalledWith({ ...DEFAULT_FILTERS, risk: "destructive" });
  });

  it("offers people, profiles, models and systems as actors", async () => {
    const { onChange } = renderBar();
    await userEvent.click(screen.getByRole("combobox", { name: "Actor" }));
    for (const name of ["Ada Admin", "Disk helper", "claude-opus-5-5", "collector"]) {
      expect(await screen.findByRole("option", { name })).toBeInTheDocument();
    }
    await userEvent.click(screen.getByRole("option", { name: "Disk helper" }));
    expect(onChange).toHaveBeenCalledWith({ ...DEFAULT_FILTERS, actor: "profile:Disk helper" });
  });

  it("clears a filter by its select's All", async () => {
    const { onChange } = renderBar({ server: "srv-db" });
    await choose("Server", "All servers");
    expect(onChange).toHaveBeenCalledWith(DEFAULT_FILTERS);
  });

  it("picks a preset range", async () => {
    const { onChange } = renderBar();
    await choose("Range", "Last hour");
    expect(onChange).toHaveBeenCalledWith({ ...DEFAULT_FILTERS, range: "1h" });
  });

  it("sets a custom range's instants from two inputs", () => {
    const { onChange } = renderBar({ range: "custom" });
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-12-01T08:30" } });
    expect(onChange).toHaveBeenCalledWith({
      ...DEFAULT_FILTERS,
      range: "custom",
      since: new Date("2026-12-01T08:30").toISOString(),
    });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-12-02T08:30" } });
    expect(onChange).toHaveBeenLastCalledWith({
      ...DEFAULT_FILTERS,
      range: "custom",
      until: new Date("2026-12-02T08:30").toISOString(),
    });
  });

  it("hides the custom inputs for a preset", () => {
    renderBar();
    expect(screen.queryByLabelText("From")).not.toBeInTheDocument();
  });

  it("shows active filters as chips, and a chip's remove clears its key", async () => {
    const { onChange } = renderBar({ risk: "change", server: "srv-db", q: "disk" });
    const chips = screen.getByRole("list", { name: "Active filters" });
    expect(within(chips).getByText("Server: db-01")).toBeInTheDocument();
    expect(within(chips).getByText("Search: disk")).toBeInTheDocument();
    await userEvent.click(within(chips).getByRole("button", { name: "Remove Risk: Change" }));
    expect(onChange).toHaveBeenCalledWith({ ...DEFAULT_FILTERS, server: "srv-db", q: "disk" });
  });

  it("shows no chips without active filters", () => {
    renderBar();
    expect(screen.queryByRole("list", { name: "Active filters" })).not.toBeInTheDocument();
  });

  it("keeps five filters behind More filters", async () => {
    const { onChange } = renderBar();
    expect(screen.queryByRole("combobox", { name: "On behalf of" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "More filters" }));
    for (const name of ["On behalf of", "Action", "Group", "Tag"]) {
      expect(await screen.findByRole("combobox", { name })).toBeInTheDocument();
    }
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "10.0.0.0/24{Enter}");
    expect(onChange).toHaveBeenCalledWith({ ...DEFAULT_FILTERS, ip: "10.0.0.0/24" });
  });

  it("hides the fixed filters, their chips included", () => {
    renderBar({ actor_type: "human" }, { actor_type: "human" });
    expect(screen.queryByRole("combobox", { name: "Actor type" })).not.toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Active filters" })).not.toBeInTheDocument();
  });

  it("refreshes on Refresh", async () => {
    const { onRefresh } = renderBar();
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(onRefresh).toHaveBeenCalled();
  });
});
