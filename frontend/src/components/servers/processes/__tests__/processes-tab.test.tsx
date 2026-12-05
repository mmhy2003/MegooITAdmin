import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mockElementSize } from "@/__tests__/helpers/element-size";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { server } from "@/components/dashboard/__tests__/fixtures";
import ProcessesTabDefault, { ProcessesTab } from "@/components/servers/processes/processes-tab";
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
const WORKER = row(813, { ppid: 812, name: "nginx-worker", user: "www-data", cpu: 3 });
const KTHREAD = row(40, { ppid: 2, name: "kworker/0:1", cpu: 0, kernel: true, protected: "kernel" });
const ROWS = [INIT, NGINX, WORKER, KTHREAD];

function watching(processes: ProcessRow[] = ROWS, extra: Partial<Extract<ServerMessage, { type: "watching" }>> = {}) {
  return {
    type: "watching",
    server_id: ID,
    time: "2026-12-05T10:00:00Z",
    ctl: 2,
    hidden: false,
    require_reason: false,
    truncated: false,
    memory_total: 1024 * 1024,
    processes,
    ...extra,
  } satisfies ServerMessage;
}

let replace: ReturnType<typeof vi.fn>;
let onDialogChange: (open: boolean) => void;

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

function tab() {
  const result = render(<ProcessesTab server={WEB_01} onDialogChange={onDialogChange} />);
  const ws = FakeWebSocket.instances[0];
  act(() => ws.open());
  return { ...result, ws };
}

/** The tab, open and showing `message`. */
function showing(message: ServerMessage = watching()) {
  const result = tab();
  act(() => result.ws.receive(message));
  return result;
}

/** The body rows of the table, each as the text of its cells. */
function bodyRows(): HTMLElement[] {
  return screen.getAllByRole("row").slice(1);
}

function names(): string[] {
  return bodyRows().map((r) => within(r).getAllByRole("cell")[1].textContent ?? "");
}

function rowOf(name: string): HTMLElement {
  const found = bodyRows().find((r) => within(r).getAllByRole("cell")[1].textContent === name);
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
  replace = vi.fn();
  onDialogChange = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  query("tab=processes");
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/server-groups/g/protected-processes") return { can_manage: false, names: [] };
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  restore();
  vi.unstubAllGlobals();
});

describe("ProcessesTab", () => {
  it("is also the default export, for next/dynamic", () => {
    expect(ProcessesTabDefault).toBe(ProcessesTab);
  });

  it("watches its server when the socket opens, and closes the socket when it goes", () => {
    const { ws, unmount } = tab();
    expect(ws.url).toMatch(/\/api\/ws\/processes$/);
    expect(ws.sent).toEqual([{ type: "watch", server_id: ID }]);
    unmount();
    expect(ws.closedByClient).toBe(true);
  });

  it("draws the table it is sent, the highest CPU first, without kernel threads", () => {
    showing();
    expect(names()).toEqual(["nginx", "nginx-worker", "systemd"]);
    const cells = within(rowOf("nginx"))
      .getAllByRole("cell")
      .map((cell) => cell.textContent);
    expect(cells.slice(0, 7)).toEqual(["812", "nginx", "www-data", "nginx.service", "12.3%", "1.0 KiB 0.1%", "Sleeping"]);
    expect(cells[7]).toBe("1");
    expect(cells[9]).toBe("/usr/bin/proc812");
    expect(screen.getByRole("columnheader", { name: "CPU" })).toHaveAttribute("aria-sort", "descending");
    expect(screen.getByRole("columnheader", { name: "PID" })).toHaveAttribute("aria-sort", "none");
    expect(screen.getByRole("status")).toHaveTextContent("Live");
  });

  it("names every column, with an empty one for the row menu", () => {
    showing();
    expect(screen.getAllByRole("columnheader").map((th) => th.textContent)).toEqual([
      "PID",
      "Name",
      "User",
      "Belongs to",
      "CPU",
      "Memory",
      "State",
      "Threads",
      "Started",
      "Command line",
      "",
    ]);
  });

  it("turns the sort around on a header click and writes it into the address", async () => {
    const { rerender } = showing();
    await userEvent.click(screen.getByRole("button", { name: "CPU" }));
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=processes&dir=asc`);

    query("tab=processes&dir=asc");
    rerender(<ProcessesTab server={WEB_01} onDialogChange={onDialogChange} />);
    expect(screen.getByRole("columnheader", { name: "CPU" })).toHaveAttribute("aria-sort", "ascending");
    expect(names()).toEqual(["systemd", "nginx-worker", "nginx"]);

    await userEvent.click(screen.getByRole("button", { name: "Name" }));
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=processes&sort=name&dir=asc`);
  });

  it("keeps only ?tab=processes when the change leaves every default", async () => {
    query("tab=processes&dir=asc");
    showing();
    await userEvent.click(screen.getByRole("button", { name: "CPU" }));
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=processes`);
  });

  it("filters the rows as the search is typed, and writes it into the address", async () => {
    showing();
    await userEvent.type(screen.getByRole("searchbox", { name: "Search processes" }), "worker");
    expect(names()).toEqual(["nginx-worker"]);
    await waitFor(() => expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=processes&q=worker`));
  });

  it("shows the search of the address", () => {
    query("tab=processes&q=systemd");
    showing();
    expect(screen.getByRole("searchbox", { name: "Search processes" })).toHaveValue("systemd");
    expect(names()).toEqual(["systemd"]);
  });

  it("indents children in the tree, and dims a parent shown only for a match", async () => {
    const { rerender } = showing();
    expect(screen.getByRole("button", { name: "Flat" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "Tree" }));
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=processes&view=tree`);

    query("tab=processes&view=tree");
    rerender(<ProcessesTab server={WEB_01} onDialogChange={onDialogChange} />);
    expect(screen.getByRole("button", { name: "Tree" })).toHaveAttribute("aria-pressed", "true");
    expect(names()).toEqual(["systemd", "nginx", "nginx-worker"]);
    const depth = (name: string) => within(rowOf(name)).getByText(name).style.paddingLeft;
    expect([depth("systemd"), depth("nginx"), depth("nginx-worker")]).toEqual(["0rem", "1rem", "2rem"]);
    expect(rowOf("nginx")).not.toHaveAttribute("data-ancestor");

    query("tab=processes&view=tree&q=worker");
    rerender(<ProcessesTab server={WEB_01} onDialogChange={onDialogChange} />);
    expect(names()).toEqual(["systemd", "nginx", "nginx-worker"]);
    expect(rowOf("nginx")).toHaveAttribute("data-ancestor");
    expect(rowOf("nginx")).toHaveClass("text-muted-foreground");
    expect(rowOf("nginx-worker")).not.toHaveAttribute("data-ancestor");
  });

  it("shows kernel threads only with the switch on", async () => {
    const { rerender } = showing();
    const toggle = screen.getByRole("switch", { name: "Kernel threads" });
    expect(toggle).not.toBeChecked();
    await userEvent.click(toggle);
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=processes&kernel=1`);

    query("tab=processes&kernel=1");
    rerender(<ProcessesTab server={WEB_01} onDialogChange={onDialogChange} />);
    expect(screen.getByRole("switch", { name: "Kernel threads" })).toBeChecked();
    expect(names()).toContain("kworker/0:1");
  });

  it("keeps the values while paused, and shows the latest on Resume", async () => {
    const { ws } = showing();
    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(screen.getByRole("status")).toHaveTextContent("Paused");
    act(() =>
      ws.receive({
        type: "changes",
        time: "2026-12-05T10:00:02Z",
        changed: [{ pid: 812, start: 81200, cpu: 50 }],
        gone: [],
        truncated: false,
      }),
    );
    expect(within(rowOf("nginx")).getByText("12.3%")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(within(rowOf("nginx")).getByText("50.0%")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Live");
  });

  it("says Reconnecting… while the socket is away", () => {
    const { ws } = showing();
    act(() => ws.drop(1006));
    expect(screen.getByRole("status")).toHaveTextContent("Reconnecting…");
  });

  it("explains a protected process's lock", async () => {
    query("tab=processes&kernel=1");
    showing();
    const lock = within(rowOf("systemd")).getByRole("img", { name: "Protected" });
    expect(within(rowOf("nginx")).queryByRole("img", { name: "Protected" })).not.toBeInTheDocument();
    await userEvent.hover(lock);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(PROTECTION_TEXT.pid_1);
  });

  it("selects a row on click", async () => {
    showing();
    expect(rowOf("nginx")).toHaveAttribute("aria-selected", "false");
    await userEvent.click(rowOf("nginx"));
    expect(rowOf("nginx")).toHaveAttribute("aria-selected", "true");
    await userEvent.click(rowOf("systemd"));
    expect(rowOf("nginx")).toHaveAttribute("aria-selected", "false");
    expect(rowOf("systemd")).toHaveAttribute("aria-selected", "true");
  });

  it("says when the list is cut", () => {
    showing(watching(ROWS, { truncated: true }));
    expect(screen.getByText("Only the first 5,000 processes are listed.")).toBeInTheDocument();
  });

  it("says when /proc hides other accounts", () => {
    showing(watching(ROWS, { hidden: true }));
    expect(
      screen.getByText("Only megoo's processes are listed: /proc hides other accounts on this server."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Only the first 5,000 processes are listed.")).not.toBeInTheDocument();
  });

  it("says when the feed stopped for lack of use, and watches again on Resume", async () => {
    const { ws } = showing();
    act(() => ws.receive({ type: "stopped", reason: "idle" }));
    expect(screen.getByText("Stopped after 30 minutes without use.")).toBeInTheDocument();
    ws.sent = [];
    await userEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(ws.sent.filter((frame) => (frame as { type: string }).type === "watch")).toEqual([
      { type: "watch", server_id: ID },
    ]);
    act(() => ws.receive(watching()));
    expect(screen.queryByText("Stopped after 30 minutes without use.")).not.toBeInTheDocument();
  });

  it("explains any other stop or refusal", () => {
    const { ws } = showing();
    act(() => ws.receive({ type: "stopped", reason: "unreachable" }));
    expect(screen.getByText("The server is not answering. Try again in a moment.")).toBeInTheDocument();
    act(() => ws.receive({ type: "refused", reason: "host_key_changed" }));
    expect(screen.getByText("The server's host key has changed. Review it before connecting.")).toBeInTheDocument();
  });

  it.each([
    ["a pointer", (el: HTMLElement) => fireEvent.pointerDown(el)],
    ["a key", (el: HTMLElement) => fireEvent.keyDown(el, { key: "ArrowDown" })],
    ["the wheel", (el: HTMLElement) => fireEvent.wheel(el)],
  ])("tells the backend someone is there on %s", (_, event) => {
    const { ws } = showing();
    ws.sent = [];
    event(rowOf("nginx"));
    expect(ws.sent).toEqual([{ type: "active" }]);
  });

  it("hides Protected names from someone who may not manage them", async () => {
    showing();
    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g/protected-processes");
    await waitFor(() => expect(apiFetch).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("button", { name: "Protected names" })).not.toBeInTheDocument();
  });

  it("opens the group's protected names from the toolbar, and watches again when the dialog closes", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/server-groups/g/protected-processes") return { can_manage: true, names: [] };
      throw new Error(`unexpected ${path}`);
    });
    const { ws } = showing();
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Protected names" }));
    expect(screen.getByRole("heading", { name: `Protected names of ${WEB_01.group_name}` })).toBeInTheDocument();
    expect(onDialogChange).toHaveBeenLastCalledWith(true);
    expect(await screen.findByText("This group has no protected names yet.")).toBeInTheDocument();

    ws.sent = [];
    await user.keyboard("{Escape}");
    expect(onDialogChange).toHaveBeenLastCalledWith(false);
    expect(ws.sent.filter((frame) => (frame as { type: string }).type === "watch")).toEqual([
      { type: "watch", server_id: ID },
    ]);
  });
});
