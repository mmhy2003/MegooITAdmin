import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mockElementSize } from "@/__tests__/helpers/element-size";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { server } from "@/components/dashboard/__tests__/fixtures";
import { ProcessesTab } from "@/components/servers/processes/processes-tab";
import { apiFetch } from "@/lib/api";
import { PROTECTION_TEXT } from "@/lib/processes/format";
import type { ProcessRow, ServerMessage } from "@/lib/processes/socket";
import type { Server } from "@/lib/servers";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const ID = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";
const MANAGER = server("web-01", null, { id: ID, can_view_processes: true, can_manage_processes: true });
const VIEWER = server("web-01", null, { id: ID, can_view_processes: true });

function row(pid: number, extra: Partial<ProcessRow> = {}): ProcessRow {
  return {
    pid,
    start: pid * 100,
    started_at: "2026-12-05T10:00:00Z",
    ppid: 1,
    name: `proc${pid}`,
    user: "root",
    state: "S",
    threads: 1,
    nice: 0,
    cpu: 1,
    rss: 1024,
    kernel: false,
    cgroup: "/system.slice/proc.service",
    label: null,
    cmdline: `/usr/bin/proc${pid}`,
    protected: null,
    ...extra,
  };
}

const INIT = row(1, { ppid: 0, name: "systemd", cpu: 0.5, protected: "pid_1" });
const NGINX = row(812, { name: "nginx", cpu: 12 });

function showing(target: Server, ctl: number | null = 2) {
  render(<ProcessesTab server={target} onDialogChange={vi.fn()} />);
  const ws = FakeWebSocket.instances[0];
  act(() => ws.open());
  act(() =>
    ws.receive({
      type: "watching",
      server_id: ID,
      time: "2026-12-05T10:00:00Z",
      ctl,
      hidden: false,
      require_reason: false,
      truncated: false,
      memory_total: 1024 * 1024,
      processes: [INIT, NGINX],
    } satisfies ServerMessage),
  );
}

function rowOf(name: string): HTMLElement {
  const found = screen
    .getAllByRole("row")
    .slice(1)
    .find((r) => within(r).getAllByRole("cell")[1]?.textContent === name);
  if (!found) throw new Error(`no row ${name}`);
  return found;
}

let restore: () => void;
beforeEach(() => {
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    cb(0);
    return 0;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
  installFakeWebSocket();
  restore = mockElementSize();
  vi.mocked(apiFetch).mockReset();
  // The tab reads the group's protected names once.
  vi.mocked(apiFetch).mockResolvedValue({ can_manage: false, names: [] });
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams("tab=processes") as unknown as ReturnType<typeof useSearchParams>,
  );
});
afterEach(() => {
  restore();
  vi.unstubAllGlobals();
});

describe("RowMenu", () => {
  it("lists the six actions and opens the same confirmation, without selecting the row", async () => {
    const user = userEvent.setup();
    showing(MANAGER);

    await user.click(screen.getByRole("button", { name: "Actions for nginx" }));
    const items = screen.getAllByRole("menuitem").map((item) => item.textContent);
    expect(items).toEqual(["End", "Kill", "Send HUP", "Send STOP", "Send CONT", "Change priority"]);
    await user.click(screen.getByRole("menuitem", { name: "Kill" }));

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/Stops the process at once \(SIGKILL\)/)).toBeInTheDocument();
    expect(within(dialog).getByText("/usr/bin/proc812")).toHaveClass("font-mono");
    expect(within(dialog).getByRole("button", { name: "Kill" })).toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Process details" })).toBeNull();
  });

  it("disables the actions of a protected row, with the reason", async () => {
    const user = userEvent.setup();
    showing(MANAGER);

    const menu = within(rowOf("systemd")).getByRole("button", { name: "Actions for systemd" });
    expect(menu).toBeDisabled();
    expect(menu).toHaveAttribute("title", PROTECTION_TEXT.pid_1);
    expect(within(rowOf("nginx")).getByRole("button", { name: "Actions for nginx" })).toBeEnabled();

    await user.click(rowOf("systemd"));
    const aside = screen.getByRole("complementary", { name: "Process details" });
    for (const name of ["End", "Kill", "More actions"]) {
      expect(within(aside).getByRole("button", { name })).toBeDisabled();
    }
    expect(within(aside).getByRole("button", { name: "End" })).toHaveAttribute("title", PROTECTION_TEXT.pid_1);
  });

  it("shows no action controls without Manage processes", async () => {
    const user = userEvent.setup();
    showing(VIEWER);

    expect(screen.queryByRole("button", { name: /^Actions for/ })).toBeNull();
    await user.click(rowOf("nginx"));
    const aside = screen.getByRole("complementary", { name: "Process details" });
    expect(within(aside).queryByRole("button", { name: "End" })).toBeNull();
    expect(within(aside).queryByRole("button", { name: "More actions" })).toBeNull();
  });

  it("disables the actions while megoo-ctl is older than version 2", async () => {
    const user = userEvent.setup();
    showing(MANAGER, 1);

    expect(screen.getByRole("button", { name: "Actions for nginx" })).toBeDisabled();
    await user.click(rowOf("nginx"));
    const aside = screen.getByRole("complementary", { name: "Process details" });
    for (const name of ["End", "Kill", "More actions"]) {
      expect(within(aside).getByRole("button", { name })).toBeDisabled();
    }
  });
});
