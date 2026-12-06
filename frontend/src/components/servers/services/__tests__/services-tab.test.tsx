import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { useRouter, useSearchParams } from "next/navigation";
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from "vitest";
import { server } from "@/components/dashboard/__tests__/fixtures";
import ServicesTabDefault, { ServicesTab } from "@/components/servers/services/services-tab";
import { ApiError, apiFetch } from "@/lib/api";
import type { Server } from "@/lib/servers";
import type { Unit, UnitsAnswer } from "@/lib/units/listing";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const ID = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";
const VIEWER = server("web-01", null, { id: ID, can_view_processes: true });
const MANAGER = server("web-01", null, { id: ID, can_view_processes: true, can_manage_services: true });
const UNITS_PATH = `/servers/${ID}/units`;

function unit(name: string, extra: Partial<Unit> = {}): Unit {
  return {
    unit: name,
    description: `The ${name} unit`,
    state: "running",
    sub: "running",
    enabled: "enabled",
    memory_bytes: 1024 * 1024,
    since: "2026-12-05T10:00:00Z",
    main_pid: 100,
    ...extra,
  };
}

const NGINX = unit("nginx.service", { description: "A high performance web server" });
const CRON = unit("cron.service");
const BROKEN = unit("broken.service", { state: "failed", sub: "failed" });
const IDLE = unit("idle.service", { state: "inactive", sub: "dead", enabled: "disabled" });
const UNITS = [NGINX, CRON, BROKEN, IDLE];

function answer(extra: Partial<UnitsAnswer> = {}): UnitsAnswer {
  return {
    status: "ok",
    read_at: "2026-12-05T14:02:41",
    truncated: false,
    require_reason: false,
    units: UNITS,
    ...extra,
  };
}

let replace: ReturnType<typeof vi.fn>;
let onDialogChange: Mock<(open: boolean) => void>;
/** What the units route answers next; a function is called with the read's number. */
let listing: (n: number) => Promise<UnitsAnswer>;
let reads: number;
let visibility: DocumentVisibilityState = "visible";
Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

/** Lets pending answers and timers up to `ms` run. */
async function wait(ms = 0) {
  await act(() => vi.advanceTimersByTimeAsync(ms));
}

async function tab(target: Server = MANAGER) {
  const result = render(<ServicesTab server={target} onDialogChange={onDialogChange} />);
  await wait();
  return result;
}

function names(): string[] {
  return screen
    .getAllByRole("row")
    .slice(1)
    .map((r) => within(r).getAllByRole("cell")[0].textContent ?? "");
}

function rowOf(name: string): HTMLElement {
  const found = screen
    .getAllByRole("row")
    .slice(1)
    .find((r) => within(r).getAllByRole("cell")[0].textContent === name);
  if (!found) throw new Error(`no row ${name}`);
  return found;
}

beforeEach(() => {
  vi.useFakeTimers();
  visibility = "visible";
  replace = vi.fn();
  onDialogChange = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  query("tab=services");
  reads = 0;
  listing = async () => answer();
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === UNITS_PATH) return listing(++reads);
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  vi.useRealTimers();
});

describe("ServicesTab", () => {
  it("is also the default export, for next/dynamic", () => {
    expect(ServicesTabDefault).toBe(ServicesTab);
  });

  it("lists running and failed units, failed first, and the rest with Show stopped units", async () => {
    await tab();
    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith(UNITS_PATH, { background: true });
    expect(names()).toEqual(["broken.service", "cron.service", "nginx.service"]);

    fireEvent.click(screen.getByRole("switch", { name: "Show stopped units" }));
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=services&stopped=1`);
  });

  it("restores the search, the stopped switch, the sort and the selected unit from the address", async () => {
    query("tab=services&q=service&stopped=1&sort=state&dir=desc&unit=nginx.service");
    await tab(VIEWER);
    expect(screen.getByRole("searchbox", { name: "Filter units" })).toHaveValue("service");
    expect(screen.getByRole("switch", { name: "Show stopped units" })).toBeChecked();
    expect(screen.getByRole("columnheader", { name: "State" })).toHaveAttribute("aria-sort", "descending");
    expect(names()).toEqual(["cron.service", "nginx.service", "idle.service", "broken.service"]);
    expect(rowOf("nginx.service")).toHaveAttribute("aria-selected", "true");
    const panel = screen.getByRole("complementary", { name: "Unit details" });
    expect(within(panel).getByRole("heading", { name: "nginx.service" })).toBeInTheDocument();
  });

  it("filters as it is typed and writes the search into the address", async () => {
    await tab();
    fireEvent.change(screen.getByRole("searchbox", { name: "Filter units" }), { target: { value: "web" } });
    expect(names()).toEqual(["nginx.service"]);
    await wait(200);
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=services&q=web`);
  });

  it("sorts by a header and writes the sort into the address", async () => {
    await tab();
    fireEvent.click(screen.getByRole("button", { name: "Memory" }));
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=services&sort=memory&dir=desc`);
  });

  it("opens a row's details and writes the unit into the address", async () => {
    await tab(VIEWER);
    fireEvent.click(rowOf("cron.service"));
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=services&unit=cron.service`);
  });

  it("closing the details takes the unit out of the address", async () => {
    query("tab=services&unit=cron.service");
    await tab(VIEWER);
    fireEvent.click(screen.getByRole("button", { name: "Close details" }));
    expect(replace).toHaveBeenLastCalledWith(`/servers/${ID}?tab=services`);
  });

  it("lists again 5 seconds after the answer, and nothing while the page is hidden", async () => {
    await tab();
    expect(reads).toBe(1);
    await wait(4_999);
    expect(reads).toBe(1);
    await wait(1);
    expect(reads).toBe(2);

    visibility = "hidden";
    document.dispatchEvent(new Event("visibilitychange"));
    await wait(20_000);
    expect(reads).toBe(2);
  });

  it("shows when the units were read", async () => {
    await tab();
    expect(screen.getByText("Updated 14:02:41")).toBeInTheDocument();
  });

  it("asks a required reason before Stop, sends it, says so and lists again at once", async () => {
    listing = async () => answer({ require_reason: true });
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === UNITS_PATH) return listing(++reads);
      if (path === `/servers/${ID}/units/nginx.service/actions`) {
        return { name: "nginx.service", verb: "stop", at: "2026-12-05T14:02:41" };
      }
      throw new Error(`unexpected ${path}`);
    });
    query("tab=services&unit=nginx.service");
    await tab();

    const panel = screen.getByRole("complementary", { name: "Unit details" });
    fireEvent.click(within(panel).getByRole("button", { name: "Stop" }));
    expect(onDialogChange).toHaveBeenLastCalledWith(true);
    const dialog = screen.getByRole("dialog", { name: "Stop nginx.service?" });
    expect(within(dialog).getByText("Stops the unit and every process in it.")).toBeInTheDocument();
    const confirm = within(dialog).getByRole("button", { name: "Stop" });
    expect(confirm).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText("Reason (required)"), { target: { value: "upgrade" } });
    fireEvent.click(confirm);
    await wait();

    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith(`/servers/${ID}/units/nginx.service/actions`, {
      body: { verb: "stop", reason: "upgrade" },
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onDialogChange).toHaveBeenLastCalledWith(false);
    expect(screen.getByRole("status", { name: "Last action" })).toHaveTextContent(
      "Stop was sent to nginx.service at 14:02:41.",
    );
    expect(reads).toBe(2);
  });

  it("shows the protected member in the dialog when the backend refuses", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === UNITS_PATH) return listing(++reads);
      throw new ApiError(409, "protected", {
        detail: "protected",
        member: { name: "nginx", pid: 812, protection: "protected_name" },
      });
    });
    query("tab=services&unit=nginx.service");
    await tab();

    const panel = screen.getByRole("complementary", { name: "Unit details" });
    fireEvent.click(within(panel).getByRole("button", { name: "Restart" }));
    const dialog = screen.getByRole("dialog", { name: "Restart nginx.service?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Restart" }));
    await wait();
    expect(
      within(dialog).getByText("nginx.service runs nginx (PID 812), a protected process. Nothing was sent."),
    ).toBeInTheDocument();
  });

  it("keeps the last rows greyed with the reason when a listing fails", async () => {
    listing = async (n) => (n === 1 ? answer() : answer({ status: "timeout", read_at: null, units: [] }));
    await tab();
    await wait(5_000);
    expect(names()).toEqual(["broken.service", "cron.service", "nginx.service"]);
    expect(screen.getByRole("table").parentElement?.parentElement).toHaveClass("opacity-60");
    expect(screen.getByText("The server did not answer in time.")).toBeInTheDocument();
  });

  it("keeps the last rows greyed when a read is rejected", async () => {
    listing = async (n) => {
      if (n === 1) return answer();
      throw new ApiError(503, "unreachable");
    };
    await tab();
    await wait(5_000);
    expect(names()).toEqual(["broken.service", "cron.service", "nginx.service"]);
    expect(screen.getByRole("table").parentElement?.parentElement).toHaveClass("opacity-60");
  });

  it("says systemd is not available before any rows", async () => {
    listing = async () => answer({ status: "not_available", read_at: null, units: [] });
    await tab();
    expect(screen.getByText("systemd is not available on this server.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("says when the list is cut", async () => {
    listing = async () => answer({ truncated: true });
    await tab();
    expect(screen.getByText("The list is cut at 1,000 units.")).toBeInTheDocument();
  });

  it("offers no verbs without Manage services and containers", async () => {
    query("tab=services&unit=nginx.service");
    await tab(VIEWER);
    const panel = screen.getByRole("complementary", { name: "Unit details" });
    expect(within(panel).queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Actions for nginx.service" })).not.toBeInTheDocument();
  });

  it("keeps a selected unit's last values when a new listing no longer has it", async () => {
    listing = async (n) => (n === 1 ? answer() : answer({ units: [CRON, BROKEN, IDLE] }));
    query("tab=services&unit=nginx.service");
    await tab(VIEWER);
    await wait(5_000);
    const panel = screen.getByRole("complementary", { name: "Unit details" });
    expect(within(panel).getByText("This unit is no longer listed.")).toBeInTheDocument();
    expect(within(panel).getByText("A high performance web server")).toBeInTheDocument();
  });
});
