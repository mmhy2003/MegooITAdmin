import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { EntryFilters } from "@/components/kb/entry-filters";
import type { KbFilters } from "@/lib/kb/filters";

const GROUPS = [
  { id: "g-staging", name: "staging" },
  { id: "g-prod", name: "prod" },
];
const SERVERS = [
  { id: "s-web", name: "web-01", group_id: "g-staging" },
  { id: "s-db", name: "db-01", group_id: "g-prod" },
];

function setup(filters: KbFilters = {}) {
  const onChange = vi.fn();
  render(<EntryFilters filters={filters} groups={GROUPS} servers={SERVERS} onChange={onChange} />);
  return { user: userEvent.setup(), onChange };
}

async function options(user: ReturnType<typeof userEvent.setup>, select: string): Promise<string[]> {
  await user.click(screen.getByRole("combobox", { name: select }));
  const names = (await screen.findAllByRole("option")).map((o) => o.textContent ?? "");
  await user.keyboard("{Escape}");
  return names;
}

describe("EntryFilters", () => {
  it("searches entries on Enter", async () => {
    const { user, onChange } = setup({ type: "runbook" });
    const box = screen.getByRole("searchbox", { name: "Search" });
    expect(box).toHaveAttribute("placeholder", "Search entries…");
    await user.type(box, "  nginx {Enter}");
    expect(onChange).toHaveBeenCalledWith({ type: "runbook", q: "nginx" });
  });

  it("filters by a tag on Enter, and clears it when blank", async () => {
    const { user, onChange } = setup({ tag: "web" });
    const tag = screen.getByRole("textbox", { name: "Tag" });
    expect(tag).toHaveValue("web");
    await user.clear(tag);
    await user.type(tag, "{Enter}");
    expect(onChange).toHaveBeenCalledWith({ tag: undefined });
  });

  it("picks a type and a state", async () => {
    const { user, onChange } = setup();
    expect(await options(user, "Type")).toEqual([
      "All types",
      "Server profile",
      "Resolution",
      "Runbook",
      "Interaction summary",
    ]);
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "Runbook" }));
    expect(onChange).toHaveBeenLastCalledWith({ type: "runbook" });

    expect(await options(user, "State")).toEqual(["All states", "Verified", "Unreviewed", "Stale"]);
    await user.click(screen.getByRole("combobox", { name: "State" }));
    await user.click(await screen.findByRole("option", { name: "Stale" }));
    expect(onChange).toHaveBeenLastCalledWith({ state: "stale" });
  });

  it("goes back to every type with All types", async () => {
    const { user, onChange } = setup({ type: "runbook" });
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "All types" }));
    expect(onChange).toHaveBeenLastCalledWith({ type: undefined });
  });

  it("offers every server, or only the chosen group's", async () => {
    const all = setup();
    expect(await options(all.user, "Server")).toEqual(["All servers", "web-01", "db-01"]);
  });

  it("offers only the chosen group's servers", async () => {
    const { user } = setup({ group: "g-prod" });
    expect(await options(user, "Server")).toEqual(["All servers", "db-01"]);
  });

  it("drops the server when another group is chosen", async () => {
    const { user, onChange } = setup({ group: "g-staging", server: "s-web" });
    await user.click(screen.getByRole("combobox", { name: "Group" }));
    await user.click(await screen.findByRole("option", { name: "prod" }));
    expect(onChange).toHaveBeenLastCalledWith({ group: "g-prod", server: undefined });
  });
});
