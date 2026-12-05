import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mockElementSize } from "@/__tests__/helpers/element-size";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { server } from "@/components/dashboard/__tests__/fixtures";
import { ProcessesTab } from "@/components/servers/processes/processes-tab";
import { ApiError, apiFetch } from "@/lib/api";
import type { ProcessRow, ServerMessage } from "@/lib/processes/socket";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const ID = "0b7c6f2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e";
const WEB_01 = server("web-01", null, { id: ID, can_view_processes: true, can_manage_processes: true });
const AT = "2026-12-05T14:03:10Z";

const NODE: ProcessRow = {
  pid: 18424,
  start: 990011,
  started_at: "2026-12-05T10:00:00Z",
  ppid: 1,
  name: "node",
  user: "app",
  state: "S",
  threads: 11,
  nice: 3,
  cpu: 40,
  rss: 4096,
  kernel: false,
  cgroup: "/system.slice/app.service",
  label: { kind: "unit", name: "app.service" },
  cmdline: "node /srv/app/server.js --port 3000",
  protected: null,
};

function watching(requireReason = false) {
  return {
    type: "watching",
    server_id: ID,
    time: "2026-12-05T14:00:00Z",
    ctl: 2,
    hidden: false,
    require_reason: requireReason,
    truncated: false,
    memory_total: 1024 * 1024,
    processes: [NODE],
  } satisfies ServerMessage;
}

/** The time of `iso` as the dialog's done line writes it, in local time. */
function clock(iso: string): string {
  const d = new Date(iso);
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, "0")).join(":");
}

async function opened(requireReason = false) {
  const onDialogChange = vi.fn();
  render(<ProcessesTab server={WEB_01} onDialogChange={onDialogChange} />);
  const ws = FakeWebSocket.instances[0];
  act(() => ws.open());
  act(() => ws.receive(watching(requireReason)));
  const user = userEvent.setup();
  await user.click(screen.getByText("node", { selector: "td span" }));
  return { user, onDialogChange, aside: screen.getByRole("complementary", { name: "Process details" }) };
}

beforeEach(() => {
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    cb(0);
    return 0;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
  installFakeWebSocket();
  vi.mocked(apiFetch).mockReset();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams("tab=processes") as unknown as ReturnType<typeof useSearchParams>,
  );
});
let restore: () => void;
beforeEach(() => {
  restore = mockElementSize();
});
afterEach(() => {
  restore();
  vi.unstubAllGlobals();
});

describe("ActionDialog", () => {
  it("confirms End, sends TERM with the start time and shows the done line above the table", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ name: "node", pid: 18424, at: AT });
    const { user, onDialogChange, aside } = await opened();

    await user.click(within(aside).getByRole("button", { name: "End" }));
    const dialog = screen.getByRole("dialog");
    expect(onDialogChange).toHaveBeenLastCalledWith(true);
    expect(within(dialog).getByText("node /srv/app/server.js --port 3000")).toHaveClass("font-mono");
    expect(within(dialog).getByText("18424")).toBeInTheDocument();
    expect(within(dialog).getByText("app.service")).toBeInTheDocument();
    expect(within(dialog).getByText(/Asks the process to stop \(SIGTERM\)/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Reason (optional)")).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "End" }));
    expect(apiFetch).toHaveBeenCalledWith(`/servers/${ID}/processes/18424/signal`, {
      body: { start: 990011, signal: "TERM", reason: null },
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("status", { name: "Last action" })).toHaveTextContent(
      `End was sent to node (PID 18424) at ${clock(AT)}.`,
    );
    expect(onDialogChange).toHaveBeenLastCalledWith(false);
  });

  it("keeps confirm disabled until a reason is typed when the group asks for one", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ name: "node", pid: 18424, at: AT });
    const { user, aside } = await opened(true);

    await user.click(within(aside).getByRole("button", { name: "End" }));
    const dialog = screen.getByRole("dialog");
    const confirm = within(dialog).getByRole("button", { name: "End" });
    expect(confirm).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Reason (required)"), "   ");
    expect(confirm).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Reason (required)"), "runaway");
    expect(within(dialog).getByText("7 / 500")).toBeInTheDocument();
    expect(confirm).toBeEnabled();

    await user.click(confirm);
    expect(apiFetch).toHaveBeenCalledWith(`/servers/${ID}/processes/18424/signal`, {
      body: { start: 990011, signal: "TERM", reason: "runaway" },
    });
  });

  it("leaves the reason optional for HUP even when the group asks for one", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ name: "node", pid: 18424, at: AT });
    const { user, aside } = await opened(true);

    await user.click(within(aside).getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Send HUP" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByLabelText("Reason (optional)")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Send HUP" }));
    expect(apiFetch).toHaveBeenCalledWith(`/servers/${ID}/processes/18424/signal`, {
      body: { start: 990011, signal: "HUP", reason: null },
    });
    expect(screen.getByRole("status", { name: "Last action" })).toHaveTextContent(
      `HUP was sent to node (PID 18424) at ${clock(AT)}.`,
    );
  });

  it("keeps the dialog open with the refusal when the PID now belongs to another process", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(409, "pid_reused"));
    const { user, aside } = await opened();

    await user.click(within(aside).getByRole("button", { name: "Kill" }));
    const dialog = screen.getByRole("dialog");
    const confirm = within(dialog).getByRole("button", { name: "Kill" });
    expect(confirm).toHaveAttribute("data-variant", "destructive");
    await user.click(confirm);
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "PID 18424 now belongs to another process. Nothing was sent.",
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "Last action" })).toBeNull();
  });

  it("sends the chosen priority, starting from the current nice value", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ name: "node", pid: 18424, at: AT });
    const { user, aside } = await opened(true);

    await user.click(within(aside).getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Change priority" }));
    const dialog = screen.getByRole("dialog");
    const input = within(dialog).getByLabelText("Priority (nice)");
    expect(input).toHaveValue(3);
    expect(within(dialog).getByLabelText("Reason (optional)")).toBeInTheDocument();
    const confirm = within(dialog).getByRole("button", { name: "Change priority" });
    expect(confirm).toHaveAttribute("data-variant", "default");

    await user.clear(input);
    await user.type(input, "25");
    expect(confirm).toBeDisabled();
    await user.clear(input);
    await user.type(input, "5");
    await user.click(confirm);
    expect(apiFetch).toHaveBeenCalledWith(`/servers/${ID}/processes/18424/priority`, {
      body: { start: 990011, priority: 5, reason: null },
    });
    expect(screen.getByRole("status", { name: "Last action" })).toHaveTextContent(
      `Priority 5 was set for node (PID 18424) at ${clock(AT)}.`,
    );
  });
});
