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

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const ID = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";
const WEB_01 = server("web-01", null, { id: ID, can_view_processes: true });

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
    label: { kind: "unit", name: "proc.service" },
    cmdline: `/usr/bin/proc${pid}`,
    protected: null,
    ...extra,
  };
}

const INIT = row(1, { ppid: 0, name: "systemd", cpu: 0.5, protected: "pid_1" });
const NGINX = row(812, { name: "nginx", user: "www-data", cpu: 12.34, label: { kind: "unit", name: "nginx.service" } });
const WORKER = row(813, {
  ppid: 812,
  name: "nginx-worker",
  user: "www-data",
  cpu: 3,
  nice: 5,
  threads: 4,
  cgroup: "/system.slice/nginx.service",
  label: { kind: "unit", name: "nginx.service" },
  cmdline: "nginx: worker process --a-very-long-argument",
});
const ROWS = [INIT, NGINX, WORKER];

function watching(extra: Partial<Extract<ServerMessage, { type: "watching" }>> = {}) {
  return {
    type: "watching",
    server_id: ID,
    time: "2026-12-05T10:00:00Z",
    ctl: 2,
    hidden: false,
    require_reason: false,
    truncated: false,
    memory_total: 1024 * 1024,
    processes: ROWS,
    ...extra,
  } satisfies ServerMessage;
}

function showing(message: ServerMessage = watching()) {
  render(<ProcessesTab server={WEB_01} onDialogChange={vi.fn()} />);
  const ws = FakeWebSocket.instances[0];
  act(() => ws.open());
  act(() => ws.receive(message));
  return ws;
}

function rowOf(name: string): HTMLElement {
  const found = screen
    .getAllByRole("row")
    .slice(1)
    .find((r) => within(r).getAllByRole("cell")[1]?.textContent === name);
  if (!found) throw new Error(`no row ${name}`);
  return found;
}

function panel(): HTMLElement {
  return screen.getByRole("complementary", { name: "Process details" });
}

function detailsSent(ws: FakeWebSocket) {
  return ws.sent.filter((m) => (m as { type: string }).type === "details");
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
  // The tab reads the group's protected names once.
  vi.mocked(apiFetch).mockReset();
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

describe("ProcessDetails", () => {
  it("shows only once a row is selected, asks for the details, and closes", async () => {
    const user = userEvent.setup();
    const ws = showing();
    expect(screen.queryByRole("complementary", { name: "Process details" })).toBeNull();
    expect(detailsSent(ws)).toEqual([]);

    await user.click(rowOf("nginx-worker"));
    const aside = panel();
    expect(detailsSent(ws)).toEqual([{ type: "details", pid: 813, start: 81300 }]);
    expect(within(aside).getByRole("heading", { name: "nginx-worker" })).toBeInTheDocument();
    expect(within(aside).getByText("Priority (nice)").nextSibling).toHaveTextContent("5");
    expect(within(aside).getByText("Threads").nextSibling).toHaveTextContent("4");
    expect(within(aside).getByText("State").nextSibling).toHaveTextContent("Sleeping");
    expect(within(aside).getByText("Belongs to").nextSibling).toHaveTextContent("nginx.service");
    expect(within(aside).getByText("nginx: worker process --a-very-long-argument")).toHaveClass("font-mono");
    expect(within(aside).getByText("/system.slice/nginx.service")).toBeInTheDocument();
    expect(within(aside).getByText("Reading…")).toBeInTheDocument();
    expect(aside.textContent).not.toMatch(/environment/i);

    await user.click(within(aside).getByRole("button", { name: "Close details" }));
    expect(screen.queryByRole("complementary", { name: "Process details" })).toBeNull();
  });

  it("shows the open ports and the open file count it is sent, and reads them again on Refresh", async () => {
    const user = userEvent.setup();
    const ws = showing();
    await user.click(rowOf("nginx-worker"));
    act(() =>
      ws.receive({
        type: "details",
        pid: 813,
        start: 81300,
        ports: [
          { address: "0.0.0.0", port: 80 },
          { address: "[::]", port: 443 },
        ],
        files: 12,
        read_at: "2026-12-05T10:00:05Z",
      }),
    );
    const aside = panel();
    expect(within(aside).getByText("0.0.0.0:80")).toHaveClass("font-mono");
    expect(within(aside).getByText("[::]:443")).toBeInTheDocument();
    expect(within(aside).getByText("Open files").nextSibling).toHaveTextContent("12");

    await user.click(within(aside).getByRole("button", { name: "Refresh" }));
    expect(detailsSent(ws)).toHaveLength(2);
    expect(within(aside).getByText("Reading…")).toBeInTheDocument();
  });

  it("says when there is no listening port, or when ss is missing", async () => {
    const user = userEvent.setup();
    const ws = showing();
    await user.click(rowOf("nginx-worker"));
    const answer = { type: "details", pid: 813, start: 81300, files: 3, read_at: "2026-12-05T10:00:05Z" } as const;
    act(() => ws.receive({ ...answer, ports: [] }));
    expect(within(panel()).getByText("No listening TCP ports.")).toBeInTheDocument();
    act(() => ws.receive({ ...answer, ports: null }));
    expect(within(panel()).getByText("ss is not installed on this server.")).toBeInTheDocument();
    expect(within(panel()).getByText("Open files").nextSibling).toHaveTextContent("3");
  });

  it("asks nothing of a server on megoo-ctl 1 and says to run the setup script again", async () => {
    const user = userEvent.setup();
    const ws = showing(watching({ ctl: 1 }));
    await user.click(rowOf("nginx-worker"));
    expect(
      within(panel()).getByText(
        "Run the setup script on this server again to use actions and to see open ports and open files.",
      ),
    ).toBeInTheDocument();
    expect(within(panel()).queryByRole("button", { name: "Refresh" })).toBeNull();
    expect(detailsSent(ws)).toEqual([]);
  });

  it("selects a parent of the chain, and asks for its details", async () => {
    const user = userEvent.setup();
    const ws = showing();
    await user.click(rowOf("nginx-worker"));
    const chain = within(panel()).getByRole("list", { name: "Parent chain" });
    expect(within(chain).getAllByRole("button").map((b) => b.textContent)).toEqual(["nginx (812)", "systemd (1)"]);

    await user.click(within(chain).getByRole("button", { name: "nginx (812)" }));
    expect(within(panel()).getByRole("heading", { name: "nginx" })).toBeInTheDocument();
    expect(rowOf("nginx")).toHaveAttribute("aria-selected", "true");
    expect(detailsSent(ws).at(-1)).toEqual({ type: "details", pid: 812, start: 81200 });
  });

  it("says why a process is protected", async () => {
    const user = userEvent.setup();
    showing();
    await user.click(rowOf("systemd"));
    expect(within(panel()).getByText(`Protected: ${PROTECTION_TEXT.pid_1}`)).toBeInTheDocument();
  });

  it("keeps the last values of a selected process that ends, and says it has ended", async () => {
    const user = userEvent.setup();
    const ws = showing();
    await user.click(rowOf("nginx-worker"));
    act(() =>
      ws.receive({
        type: "changes",
        time: "2026-12-05T10:00:02Z",
        changed: [],
        gone: [{ pid: 813, start: 81300 }],
        truncated: false,
      }),
    );
    const aside = panel();
    expect(within(aside).getByText("This process has ended.")).toBeInTheDocument();
    expect(within(aside).getByRole("heading", { name: "nginx-worker" })).toBeInTheDocument();
    expect(within(aside).getByText("Threads").nextSibling).toHaveTextContent("4");
    expect(within(aside).queryByRole("button", { name: "Refresh" })).toBeNull();
  });

  it("keeps a selected process that ends on megoo-ctl 1, where no details are read", async () => {
    const user = userEvent.setup();
    const ws = showing(watching({ ctl: 1 }));
    await user.click(rowOf("nginx-worker"));
    expect(detailsSent(ws)).toEqual([]);
    act(() =>
      ws.receive({
        type: "changes",
        time: "2026-12-05T10:00:02Z",
        changed: [],
        gone: [{ pid: 813, start: 81300 }],
        truncated: false,
      }),
    );
    const aside = panel();
    expect(within(aside).getByText("This process has ended.")).toBeInTheDocument();
    expect(within(aside).getByRole("heading", { name: "nginx-worker" })).toBeInTheDocument();
  });

  it("shows why the details could not be read", async () => {
    const user = userEvent.setup();
    const ws = showing();
    await user.click(rowOf("nginx-worker"));
    act(() => ws.receive({ type: "details_failed", pid: 813, start: 81300, reason: "unreachable" }));
    expect(within(panel()).getByText("The server is not answering. Try again in a moment.")).toBeInTheDocument();
    act(() => ws.receive({ type: "details_failed", pid: 813, start: 81300, reason: "process_gone" }));
    expect(within(panel()).getByText("This process has ended.")).toBeInTheDocument();
  });
});
