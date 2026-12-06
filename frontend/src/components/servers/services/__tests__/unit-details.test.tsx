import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { server } from "@/components/dashboard/__tests__/fixtures";
import { UnitDetails } from "@/components/servers/services/unit-details";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { encodeSource } from "@/lib/logs/sources";
import { formatBytes } from "@/lib/metrics";
import { formatStarted } from "@/lib/processes/format";
import { readUnitLines, type Unit, type UnitLinesAnswer } from "@/lib/units/listing";
import type { Server } from "@/lib/servers";
import { listingText } from "@/lib/workloads";

vi.mock("@/lib/units/listing", async (orig) => ({
  ...(await orig<typeof import("@/lib/units/listing")>()),
  readUnitLines: vi.fn(),
}));

const ID = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";
const VIEWER = server("web-01", null, { id: ID, can_view_processes: true });
const READER = server("web-01", null, { id: ID, can_view_processes: true, can_view_logs: true });

const NGINX: Unit = {
  unit: "nginx.service",
  description: "A high performance web server",
  state: "active",
  sub: "exited",
  enabled: "enabled",
  memory_bytes: 12 * 1024 * 1024,
  since: "2026-12-05T10:00:00Z",
  main_pid: 812,
};

const LINES: UnitLinesAnswer = {
  status: "ok",
  read_at: "2026-12-05T10:05:00Z",
  lines: [
    { time: "2026-12-05T10:01:00Z", priority: "info", text: "Started nginx." },
    { time: "2026-12-05T10:02:00Z", priority: null, text: "worker ready" },
  ],
};

function showing(target: Server, { unit = NGINX, gone = false, canManage = false } = {}) {
  const props = { onVerb: vi.fn(), onClose: vi.fn() };
  render(<UnitDetails server={target} unit={unit} gone={gone} canManage={canManage} {...props} />);
  return props;
}

function panel(): HTMLElement {
  return screen.getByRole("complementary", { name: "Unit details" });
}

function field(title: string): string {
  const term = within(panel()).getByText(title, { selector: "dt" });
  return term.nextElementSibling?.textContent ?? "";
}

beforeEach(() => {
  vi.mocked(readUnitLines).mockReset();
  vi.mocked(readUnitLines).mockResolvedValue(LINES);
});

describe("UnitDetails", () => {
  it("shows the unit's values and description", () => {
    showing(VIEWER);

    expect(within(panel()).getByRole("heading", { name: "nginx.service" })).toBeInTheDocument();
    expect(within(panel()).getByText("A high performance web server")).toBeInTheDocument();
    expect(field("State")).toBe("active (exited)");
    expect(field("Starts at boot")).toBe("enabled");
    expect(field("Memory")).toBe(formatBytes(12 * 1024 * 1024));
    expect(field("Since")).toBe(formatStarted("2026-12-05T10:00:00Z"));
    expect(field("Main PID")).toBe("812");
  });

  it("shows dashes for what is not known", () => {
    showing(VIEWER, { unit: { ...NGINX, memory_bytes: null, since: null, main_pid: null } });

    expect(field("Memory")).toBe("—");
    expect(field("Since")).toBe("—");
    expect(field("Main PID")).toBe("—");
  });

  it("closes", async () => {
    const user = userEvent.setup();
    const { onClose } = showing(VIEWER);

    await user.click(screen.getByRole("button", { name: "Close details" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("shows no verb buttons without Manage services", () => {
    showing(VIEWER);
    expect(within(panel()).queryByRole("group", { name: "Actions" })).toBeNull();
  });

  it("shows the verbs with Manage services, disabled by the same rules, and sends the chosen one", async () => {
    const user = userEvent.setup();
    const { onVerb } = showing(VIEWER, { canManage: true });

    const group = within(panel()).getByRole("group", { name: "Actions" });
    const buttons = within(group).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual(["Start", "Stop", "Restart", "Reload", "Enable", "Disable"]);
    expect(buttons.filter((b) => !(b as HTMLButtonElement).disabled).map((b) => b.textContent)).toEqual([
      "Stop", "Restart", "Reload", "Disable",
    ]);
    await user.click(within(group).getByRole("button", { name: "Stop" }));
    expect(onVerb).toHaveBeenCalledExactlyOnceWith("stop");
  });

  it("reads the last log lines once when it opens and again on Refresh", async () => {
    const user = userEvent.setup();
    showing(READER);

    const list = await within(panel()).findByRole("list", { name: "Last log lines" });
    expect(readUnitLines).toHaveBeenCalledExactlyOnceWith(ID, "nginx.service");
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent(formatStarted("2026-12-05T10:01:00Z"));
    expect(items[0]).toHaveTextContent("info");
    expect(items[0]).toHaveTextContent("Started nginx.");
    expect(items[1]).toHaveTextContent("worker ready");

    await user.click(within(panel()).getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(readUnitLines).toHaveBeenCalledTimes(2));
  });

  it("links to the unit's journal on the Logs tab", async () => {
    showing(READER);

    const src = encodeSource({
      kind: "journal", server_id: ID, unit: "nginx.service", priority: null, this_boot: false,
    });
    expect(await within(panel()).findByRole("link", { name: "Open in Logs" })).toHaveAttribute(
      "href",
      `/servers/${ID}?tab=logs&src=${encodeURIComponent(src)}`,
    );
  });

  it("says when there are no log lines", async () => {
    vi.mocked(readUnitLines).mockResolvedValue({ ...LINES, lines: [] });
    showing(READER);

    expect(await within(panel()).findByText("No log lines.")).toBeInTheDocument();
  });

  it("says why the lines could not be read", async () => {
    vi.mocked(readUnitLines).mockResolvedValue({ status: "worker_unavailable", read_at: null, lines: [] });
    showing(READER);

    expect(await within(panel()).findByText(listingText("worker_unavailable", "units"))).toBeInTheDocument();
  });

  it("says why a refused read failed", async () => {
    vi.mocked(readUnitLines).mockRejectedValue(new ApiError(404, "server_not_found"));
    showing(READER);

    expect(await within(panel()).findByText(messageFor("server_not_found"))).toBeInTheDocument();
  });

  it("asks for View logs and reads nothing without it", () => {
    showing(VIEWER);

    expect(within(panel()).getByText("You need View logs in Production to see log lines.")).toBeInTheDocument();
    expect(readUnitLines).not.toHaveBeenCalled();
  });

  it("keeps the last values of a unit that is no longer listed", () => {
    showing(VIEWER, { gone: true });

    expect(within(panel()).getByText("This unit is no longer listed.")).toBeInTheDocument();
    expect(field("State")).toBe("active (exited)");
  });
});
