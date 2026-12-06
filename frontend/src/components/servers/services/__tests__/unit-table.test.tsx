import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { UnitTable } from "@/components/servers/services/unit-table";
import { TONE_CLASSES } from "@/lib/checks";
import { formatBytes } from "@/lib/metrics";
import { formatStarted } from "@/lib/processes/format";
import type { Unit } from "@/lib/units/listing";
import { DEFAULT_UNIT_VIEW, type UnitView } from "@/lib/units/view";

const ID = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";

function unit(name: string, extra: Partial<Unit> = {}): Unit {
  return {
    unit: name,
    description: `${name} description`,
    state: "running",
    sub: "running",
    enabled: "enabled",
    memory_bytes: 12 * 1024 * 1024,
    since: "2026-12-05T10:00:00Z",
    main_pid: 812,
    ...extra,
  };
}

const NGINX = unit("nginx.service");
const BACKUP = unit("backup.service", { state: "failed", sub: "failed", memory_bytes: null, since: null });
const CRON = unit("cron.service", { state: "activating", sub: "start" });
const IDLE = unit("idle.service", { state: "inactive", sub: "dead", enabled: "disabled" });

function showing({
  units = [NGINX, BACKUP, CRON, IDLE],
  view = DEFAULT_UNIT_VIEW,
  selected = null,
  stale = false,
  canManage = false,
}: { units?: Unit[]; view?: UnitView; selected?: string | null; stale?: boolean; canManage?: boolean } = {}) {
  const props = { onSort: vi.fn(), onSelect: vi.fn(), onVerb: vi.fn() };
  render(
    <UnitTable
      units={units}
      view={view}
      selected={selected}
      stale={stale}
      canManage={canManage}
      canViewLogs={false}
      serverId={ID}
      {...props}
    />,
  );
  return props;
}

function rowOf(name: string): HTMLElement {
  const found = screen
    .getAllByRole("row")
    .slice(1)
    .find((r) => within(r).getAllByRole("cell")[0]?.textContent === name);
  if (!found) throw new Error(`no row ${name}`);
  return found;
}

function cells(name: string): string[] {
  return within(rowOf(name)).getAllByRole("cell").map((cell) => cell.textContent ?? "");
}

describe("UnitTable", () => {
  it("shows the columns and one row per unit", () => {
    showing();

    expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "Unit", "Description", "State", "Starts at boot", "Memory", "Since", "",
    ]);
    expect(cells("nginx.service").slice(0, 6)).toEqual([
      "nginx.service",
      "nginx.service description",
      "running",
      "enabled",
      formatBytes(12 * 1024 * 1024),
      formatStarted("2026-12-05T10:00:00Z"),
    ]);
  });

  it("shows a dash for an unknown memory and Since", () => {
    showing();
    expect(cells("backup.service").slice(4, 6)).toEqual(["—", "—"]);
  });

  it("colours the state badge by state", () => {
    showing();

    expect(within(rowOf("backup.service")).getByText("failed")).toHaveClass(...TONE_CLASSES.pink.split(" "));
    expect(within(rowOf("nginx.service")).getByText("running")).toHaveClass(...TONE_CLASSES.green.split(" "));
    expect(within(rowOf("cron.service")).getByText("activating")).toHaveClass(...TONE_CLASSES.amber.split(" "));
    expect(within(rowOf("idle.service")).getByText("inactive")).toHaveClass(TONE_CLASSES.muted);
  });

  it("sorts on a header click and marks the sorted header", async () => {
    const user = userEvent.setup();
    const { onSort } = showing({ view: { ...DEFAULT_UNIT_VIEW, sort: "memory", dir: "desc" } });

    expect(screen.getByRole("columnheader", { name: "Memory" })).toHaveAttribute("aria-sort", "descending");
    expect(screen.getByRole("columnheader", { name: "Unit" })).toHaveAttribute("aria-sort", "none");
    await user.click(screen.getByRole("button", { name: "Since" }));
    expect(onSort).toHaveBeenCalledExactlyOnceWith("since");
  });

  it("selects a unit on a row click and marks the selected row", async () => {
    const user = userEvent.setup();
    const { onSelect } = showing({ selected: "cron.service" });

    expect(rowOf("cron.service")).toHaveAttribute("aria-selected", "true");
    expect(rowOf("nginx.service")).toHaveAttribute("aria-selected", "false");
    await user.click(rowOf("nginx.service"));
    expect(onSelect).toHaveBeenCalledExactlyOnceWith(NGINX);
  });

  it("selects a unit with Enter", async () => {
    const user = userEvent.setup();
    const { onSelect } = showing();

    rowOf("idle.service").focus();
    await user.keyboard("{Enter}");
    expect(onSelect).toHaveBeenCalledExactlyOnceWith(IDLE);
  });

  it("holds each row's menu with Manage services", () => {
    showing({ canManage: true });
    expect(within(rowOf("nginx.service")).getByRole("button", { name: "Actions for nginx.service" })).toBeEnabled();
  });

  it("greys the table while its rows are stale", () => {
    showing({ stale: true });
    expect(screen.getByRole("table").closest(".opacity-60")).not.toBeNull();
  });

  it("does not grey fresh rows", () => {
    showing();
    expect(screen.getByRole("table").closest(".opacity-60")).toBeNull();
  });

  it("says so when no unit is shown", () => {
    showing({ units: [] });
    expect(screen.getByText("No units to show.")).toBeInTheDocument();
  });
});
