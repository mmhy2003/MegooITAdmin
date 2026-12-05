import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { UnitMenu } from "@/components/servers/services/unit-menu";
import { encodeSource } from "@/lib/logs/sources";
import type { Unit } from "@/lib/units/listing";

const ID = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";

function unit(extra: Partial<Unit> = {}): Unit {
  return {
    unit: "nginx.service",
    description: "A high performance web server",
    state: "running",
    sub: "running",
    enabled: "enabled",
    memory_bytes: 12 * 1024 * 1024,
    since: "2026-12-05T10:00:00Z",
    main_pid: 812,
    ...extra,
  };
}

function showing(target: Unit, { canManage = true, canViewLogs = false, onVerb = vi.fn() } = {}) {
  render(<UnitMenu serverId={ID} unit={target} canManage={canManage} canViewLogs={canViewLogs} onVerb={onVerb} />);
  return onVerb;
}

async function opened(target: Unit, options: Parameters<typeof showing>[1] = {}) {
  const user = userEvent.setup();
  const onVerb = showing(target, options);
  await user.click(screen.getByRole("button", { name: `Actions for ${target.unit}` }));
  return { user, onVerb };
}

function enabledItems(): string[] {
  return screen
    .getAllByRole("menuitem")
    .filter((item) => item.getAttribute("aria-disabled") !== "true")
    .map((item) => item.textContent ?? "");
}

describe("UnitMenu", () => {
  it("lists the six verbs, Start disabled on a running unit and Enable on an enabled one", async () => {
    await opened(unit());

    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "Start", "Stop", "Restart", "Reload", "Enable", "Disable",
    ]);
    expect(enabledItems()).toEqual(["Stop", "Restart", "Reload", "Disable"]);
  });

  it("disables Stop and Reload on an inactive unit", async () => {
    await opened(unit({ state: "inactive", sub: "dead", enabled: "disabled" }));

    expect(enabledItems()).toEqual(["Start", "Restart", "Enable", "Disable"]);
  });

  it("disables Enable and Disable on a static or masked unit", async () => {
    await opened(unit({ enabled: "static" }));
    expect(enabledItems()).toEqual(["Stop", "Restart", "Reload"]);
  });

  it("disables Enable and Disable on a masked unit", async () => {
    await opened(unit({ enabled: "masked" }));
    expect(enabledItems()).toEqual(["Stop", "Restart", "Reload"]);
  });

  it("calls onVerb with the chosen verb", async () => {
    const { user, onVerb } = await opened(unit());

    await user.click(screen.getByRole("menuitem", { name: "Restart" }));
    expect(onVerb).toHaveBeenCalledExactlyOnceWith("restart");
  });

  it("links to the unit's journal on the Logs tab with View logs", async () => {
    await opened(unit(), { canManage: false, canViewLogs: true });

    const src = encodeSource({
      kind: "journal", server_id: ID, unit: "nginx.service", priority: null, this_boot: false,
    });
    expect(screen.getByRole("menuitem", { name: "Open in Logs" })).toHaveAttribute(
      "href",
      `/servers/${ID}?tab=logs&src=${encodeURIComponent(src)}`,
    );
    expect(screen.queryByRole("menuitem", { name: "Start" })).toBeNull();
  });

  it("shows no menu button without Manage services and without View logs", () => {
    showing(unit(), { canManage: false, canViewLogs: false });
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("never passes the click on to the row", async () => {
    const user = userEvent.setup();
    const onRow = vi.fn();
    render(
      <table>
        <tbody>
          <tr onClick={onRow} onKeyDown={onRow}>
            <td>
              <UnitMenu serverId={ID} unit={unit()} canManage canViewLogs={false} onVerb={vi.fn()} />
            </td>
          </tr>
        </tbody>
      </table>,
    );

    await user.click(screen.getByRole("button", { name: "Actions for nginx.service" }));
    expect(onRow).not.toHaveBeenCalled();
  });
});
