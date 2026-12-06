import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { server } from "@/components/dashboard/__tests__/fixtures";
import { LiveContainers } from "@/components/servers/checks/live-containers";
import { apiFetch } from "@/lib/api";
import type { Container, ServerCheck } from "@/lib/checks";
import type { LiveAnswer, LiveContainer } from "@/lib/containers/live";
import { encodeSource } from "@/lib/logs/sources";
import type { Server } from "@/lib/servers";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const ID = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";
const VIEWER = server("web-01", null, { id: ID, can_view_processes: true });
const MANAGER = server("web-01", null, { id: ID, can_view_processes: true, can_manage_services: true });
const LIVE_PATH = `/servers/${ID}/containers/live`;
const WEB_ID = "1".repeat(64);
const now = new Date("2026-12-05T14:02:00");

const CHECK: ServerCheck<"containers"> = {
  kind: "containers",
  status: "ok",
  checked_at: "2026-12-05T14:01:40",
  every_seconds: 30,
  data: { total: 3, running: 2, not_running: 1 },
  data_at: "2026-12-05T14:01:40",
};

function live(name: string, id: string, extra: Partial<LiveContainer> = {}): LiveContainer {
  return {
    container_id: id,
    name,
    image: "nginx:1.27",
    compose_project: null,
    compose_service: null,
    state: "running",
    status: "Up 3 days",
    cpu_usec: 1_000_000,
    memory_bytes: 64 * 1024 * 1024,
    ...extra,
  };
}

const WEB = live("shop-web-1", WEB_ID, { compose_project: "shop", compose_service: "web" });
const DB = live("shop-db-1", "2".repeat(64), {
  image: "postgres:17",
  compose_project: "shop",
  compose_service: "db",
  cpu_usec: 5_000_000,
  memory_bytes: null,
});
const ADHOC = live("hello-adhoc", "3".repeat(64), {
  image: "busybox:1.37",
  state: "exited",
  status: "Exited (0) 2 hours ago",
  cpu_usec: null,
  memory_bytes: null,
});

const STORED: Container[] = [WEB, DB, ADHOC].map((item) => ({
  container_id: item.container_id,
  name: item.name,
  image: item.image,
  compose_project: item.compose_project,
  compose_service: item.compose_service,
  state: item.state,
  status: item.status,
  runtime: "docker",
  first_seen_at: "2026-12-01T10:00:00Z",
  last_seen_at: "2026-12-05T14:01:40Z",
}));

function answer(extra: Partial<LiveAnswer> = {}): LiveAnswer {
  return {
    status: "ok",
    read_at: "2026-12-05T14:02:41",
    clock: 1000,
    require_reason: false,
    containers: [WEB, DB, ADHOC],
    ...extra,
  };
}

/** What the live route answers next; called with the read's number. */
let listing: (n: number) => Promise<LiveAnswer>;
let reads: number;
let visibility: DocumentVisibilityState = "visible";
Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });

/** Lets pending answers and timers up to `ms` run. */
async function wait(ms = 0) {
  await act(() => vi.advanceTimersByTimeAsync(ms));
}

async function shown(target: Server = MANAGER, stored: Container[] = STORED) {
  const result = render(<LiveContainers server={target} stored={stored} check={CHECK} now={now} />);
  await wait();
  return result;
}

function rowOf(name: string): HTMLElement {
  return screen.getByText(name).closest("tr") as HTMLElement;
}

function cells(name: string): string[] {
  return within(rowOf(name))
    .getAllByRole("cell")
    .map((cell) => cell.textContent ?? "");
}

/** Opens a row's menu from the keyboard (the pointer path waits on real timers). */
async function menuOf(name: string) {
  fireEvent.keyDown(screen.getByRole("button", { name: `Actions for ${name}` }), { key: "Enter" });
  await wait();
}

beforeEach(() => {
  vi.useFakeTimers();
  visibility = "visible";
  reads = 0;
  listing = async () => answer();
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === LIVE_PATH) return listing(++reads);
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  vi.useRealTimers();
});

describe("LiveContainers", () => {
  it("draws one table per Compose project, with CPU and Memory and no Last seen", async () => {
    await shown();
    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith(LIVE_PATH, { background: true });
    expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual([
      "shop",
      "No Compose project",
    ]);
    for (const name of ["Name", "Service", "Image", "State", "Status", "CPU", "Memory"]) {
      expect(screen.getAllByRole("columnheader", { name })).toHaveLength(2);
    }
    expect(screen.queryByRole("columnheader", { name: "Last seen" })).not.toBeInTheDocument();
    expect(cells("shop-web-1").slice(0, 7)).toEqual([
      "shop-web-1", "web", "nginx:1.27", "running", "Up 3 days", "—", "64 MiB",
    ]);
    expect(cells("shop-db-1")[6]).toBe("—");
    expect(screen.getByText("Updated 14:02:41")).toBeInTheDocument();
  });

  it("shows CPU as a share of one core from the second listing on, every 5 seconds while visible", async () => {
    listing = async (n) =>
      n === 1
        ? answer()
        : answer({
            clock: 1002,
            read_at: "2026-12-05T14:02:43",
            containers: [{ ...WEB, cpu_usec: 2_000_000 }, DB, ADHOC],
          });
    await shown();
    expect(reads).toBe(1);
    await wait(4_999);
    expect(reads).toBe(1);
    await wait(1);
    expect(reads).toBe(2);
    expect(cells("shop-web-1")[5]).toBe("50.0%");
    expect(cells("shop-db-1")[5]).toBe("0.0%");
    expect(cells("hello-adhoc")[5]).toBe("—");
    expect(screen.getByText("Updated 14:02:43")).toBeInTheDocument();

    visibility = "hidden";
    document.dispatchEvent(new Event("visibilitychange"));
    await wait(20_000);
    expect(reads).toBe(2);
  });

  it("offers the verbs with Manage services and containers, disabled where they do not apply, and logs", async () => {
    await shown({ ...MANAGER, can_view_logs: true });
    await menuOf("shop-web-1");
    const items = screen.getAllByRole("menuitem");
    expect(items.map((item) => item.textContent)).toEqual(["Start", "Stop", "Restart", "Open live logs"]);
    expect(items[0]).toHaveAttribute("aria-disabled", "true");
    expect(items[1]).not.toHaveAttribute("aria-disabled");
    const src = encodeSource({ kind: "container", server_id: ID, container_id: WEB_ID, name: "shop-web-1" });
    expect(screen.getByRole("menuitem", { name: "Open live logs" })).toHaveAttribute(
      "href",
      `/servers/${ID}?tab=logs&src=${encodeURIComponent(src)}`,
    );
  });

  it("disables Stop on an exited container", async () => {
    await shown();
    await menuOf("hello-adhoc");
    expect(screen.getByRole("menuitem", { name: "Stop" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("menuitem", { name: "Start" })).not.toHaveAttribute("aria-disabled");
    expect(screen.queryByRole("menuitem", { name: "Open live logs" })).not.toBeInTheDocument();
  });

  it("offers only live logs with View logs alone, and no menu without either right", async () => {
    const { unmount } = await shown(server("web-01", null, { id: ID, can_view_processes: true, can_view_logs: true }));
    await menuOf("shop-web-1");
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Open live logs"]);
    unmount();

    await shown(VIEWER);
    expect(screen.queryByRole("button", { name: /^Actions for/ })).not.toBeInTheDocument();
  });

  it("asks an optional reason before Restart, says it was sent and lists again at once", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === LIVE_PATH) return listing(++reads);
      if (path === `/servers/${ID}/containers/${WEB_ID}/actions`) {
        return { name: "shop-web-1", verb: "restart", at: "2026-12-05T14:02:41" };
      }
      throw new Error(`unexpected ${path}`);
    });
    await shown();
    await menuOf("shop-web-1");
    fireEvent.click(screen.getByRole("menuitem", { name: "Restart" }));
    await wait();
    const dialog = screen.getByRole("dialog", { name: "Restart shop-web-1?" });
    expect(within(dialog).getByText("Stops the container and starts it again.")).toBeInTheDocument();
    expect(within(dialog).getByText("nginx:1.27")).toBeInTheDocument();
    expect(within(dialog).getByText("shop")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Reason (optional)")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Restart" }));
    await wait();

    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith(`/servers/${ID}/containers/${WEB_ID}/actions`, {
      body: { verb: "restart", reason: null },
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Last action" })).toHaveTextContent(
      "Restart was sent to shop-web-1 at 14:02:41.",
    );
    expect(reads).toBe(2);
  });

  it("requires a reason before Stop when the group asks for one", async () => {
    listing = async () => answer({ require_reason: true });
    await shown();
    await menuOf("shop-web-1");
    fireEvent.click(screen.getByRole("menuitem", { name: "Stop" }));
    await wait();
    const dialog = screen.getByRole("dialog", { name: "Stop shop-web-1?" });
    expect(within(dialog).getByLabelText("Reason (required)")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Stop" })).toBeDisabled();
  });

  it("falls back to the stored rows with dashes when the listing fails", async () => {
    listing = async () => answer({ status: "timeout", read_at: null, clock: null, containers: [] });
    await shown();
    expect(
      screen.getByText("Could not read the server. The list is from 14:01:40; CPU and memory are not known."),
    ).toBeInTheDocument();
    expect(cells("shop-web-1").slice(5, 7)).toEqual(["—", "—"]);
    expect(screen.queryByText(/^Updated/)).not.toBeInTheDocument();
  });

  it("falls back to the stored rows when the read itself fails after a good one", async () => {
    listing = async (n) => {
      if (n === 1) return answer();
      throw new Error("network");
    };
    await shown();
    await wait(5_000);
    expect(screen.getByText(/^Could not read the server\./)).toBeInTheDocument();
    expect(cells("shop-web-1")[6]).toBe("—");
  });

  it.each([
    ["not_available", "Docker is not installed on this server."],
    ["denied", "The server refused megoo-ctl. Run the setup script on this server again."],
  ] as const)("says why when the listing answers %s", async (status, text) => {
    listing = async () => answer({ status, read_at: null, clock: null, containers: [] });
    await shown();
    expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.queryByText(/^Could not read the server\./)).not.toBeInTheDocument();
  });

  it("says the server has no containers when the listing finds none", async () => {
    listing = async () => answer({ containers: [] });
    await shown(MANAGER, []);
    expect(screen.getByText("No containers on this server.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
