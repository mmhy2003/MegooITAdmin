import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { ConnectDialog } from "@/components/terminal/connect-dialog";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import { ApiError, apiFetch } from "@/lib/api";
import { DEFAULT_SETTINGS } from "@/lib/logs/sources";
import type { Server } from "@/lib/servers";
import { stubFactory } from "@/lib/terminal/__tests__/stub-terminal";
import type { TerminalAccess } from "@/lib/terminal/policy";
import type { SessionSnapshot } from "@/lib/terminal/session";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const SERVER = {
  id: "s-1",
  name: "web-1",
  os: "linux",
  group_id: "g-prod",
  group_name: "production",
  connection_settings: { username: "megoo", terminal_accounts: ["ops", "deploy"] },
  host_key_state: "pinned",
  can_connect: true,
} as Server;

const OPEN: TerminalAccess = {
  accounts: ["ops", "deploy"],
  require_reason: false,
  require_second_factor: false,
  second_factor_fresh_until: null,
  hours: null,
  hours_allow_now: true,
  local_time: null,
  idle_minutes: 15,
};

const HOURS = { days: [1, 2, 3, 4, 5], from: "08:00", to: "18:00", time_zone: "Africa/Cairo" };

let push: ReturnType<typeof vi.fn>;
let onOpenChange: ReturnType<typeof vi.fn<(open: boolean) => void>>;
let store: TerminalStore;

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

/** Answer terminal-access with `access` (or never), and the second-factor route with `code`. */
function mockApi(access: TerminalAccess | null, code: ApiError | null = null) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/servers/s-1/terminal-access") return access ?? new Promise(() => {});
    if (path === "/server-groups/g-prod/second-factor") {
      if (code) throw code;
      return { fresh_until: "2026-11-29T10:10:00Z" };
    }
    throw new Error(`unexpected ${path}`);
  });
}

function renderDialog(beside?: boolean) {
  return render(
    <TerminalProvider createTerminal={stubFactory().factory}>
      <Grab />
      <ConnectDialog server={SERVER} open onOpenChange={onOpenChange} beside={beside} />
    </TerminalProvider>,
  );
}

function lastSocket(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

function connectButton() {
  return screen.getByRole("button", { name: "Connect" });
}

beforeEach(() => {
  installFakeWebSocket();
  vi.mocked(apiFetch).mockReset();
  push = vi.fn();
  onOpenChange = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push, replace: vi.fn(), refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ConnectDialog", () => {
  it("reads the server's terminal access, with Connect disabled meanwhile", () => {
    mockApi(null);
    renderDialog();

    expect(screen.getByRole("dialog", { name: "Connect to web-1" })).toBeInTheDocument();
    expect(screen.getByText("Loading…")).toBeInTheDocument();
    expect(connectButton()).toBeDisabled();
    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith("/servers/s-1/terminal-access");
  });

  it("says the session is recorded, with what is typed", async () => {
    mockApi(OPEN);
    renderDialog();

    expect(await screen.findByText("This session is recorded, with what you type.")).toBeInTheDocument();
  });

  it("opens a terminal as the first account with the trimmed reason, then goes to Sessions", async () => {
    const user = userEvent.setup();
    mockApi(OPEN);
    renderDialog();

    expect(await screen.findByRole("combobox", { name: "Account" })).toHaveTextContent("ops");
    expect(screen.getByLabelText("Reason (optional)")).toHaveAttribute("maxLength", "500");
    expect(screen.getByText("Allowed hours: Any time")).toBeInTheDocument();
    expect(screen.getByText("Ends after 15 minutes without typing.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Authenticator code")).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Reason (optional)"), "  check disk  ");
    await user.click(connectButton());
    const ws = lastSocket();
    act(() => ws.open());
    expect(ws.sent).toEqual([
      { type: "open", server_id: "s-1", account: "ops", reason: "check disk", cols: 80, rows: 24 },
    ]);
    expect(screen.getByRole("button", { name: "Connecting…" })).toBeDisabled();
    expect(push).not.toHaveBeenCalled();

    await act(async () => ws.receive({ type: "accepted" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(push).toHaveBeenCalledWith("/sessions");
    expect((store.snapshot().sessions[0] as SessionSnapshot).info).toEqual({
      serverId: "s-1",
      serverName: "web-1",
      account: "ops",
      reason: "check disk",
    });
  });

  it("opens as another account picked, with no reason when none is given", async () => {
    const user = userEvent.setup();
    mockApi(OPEN);
    renderDialog();

    await user.click(await screen.findByRole("combobox", { name: "Account" }));
    await user.click(await screen.findByRole("option", { name: "deploy" }));
    await user.click(connectButton());
    const ws = lastSocket();
    act(() => ws.open());
    expect(ws.sent).toEqual([{ type: "open", server_id: "s-1", account: "deploy", reason: null, cols: 80, rows: 24 }]);
  });

  it("keeps Connect disabled while a required reason is empty", async () => {
    const user = userEvent.setup();
    mockApi({ ...OPEN, require_reason: true });
    renderDialog();

    const reason = await screen.findByLabelText("Reason (required)");
    expect(connectButton()).toBeDisabled();
    await user.type(reason, "   ");
    expect(connectButton()).toBeDisabled();
    await user.type(reason, "deploy fix");
    expect(connectButton()).toBeEnabled();
  });

  it("posts the code before it opens the socket", async () => {
    const user = userEvent.setup();
    mockApi({ ...OPEN, require_second_factor: true });
    renderDialog();

    const code = await screen.findByLabelText("Authenticator code");
    expect(code).toHaveAttribute("inputMode", "numeric");
    expect(code).toHaveAttribute("autoComplete", "one-time-code");
    expect(connectButton()).toBeDisabled();
    await user.type(code, "123456");
    await user.click(connectButton());

    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith("/server-groups/g-prod/second-factor", {
      method: "POST",
      body: { code: "123456" },
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
  });

  it("shows a wrong code's text and opens no socket", async () => {
    const user = userEvent.setup();
    mockApi({ ...OPEN, require_second_factor: true }, new ApiError(401, "wrong_code"));
    renderDialog();

    await user.type(await screen.findByLabelText("Authenticator code"), "000000");
    await user.click(connectButton());

    expect(
      await screen.findByText("That code is not right. Check the clock of your phone and try again."),
    ).toBeInTheDocument();
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(connectButton()).toBeEnabled();
  });

  it("asks for no code while one given earlier is still fresh", async () => {
    mockApi({
      ...OPEN,
      require_second_factor: true,
      second_factor_fresh_until: new Date(Date.now() + 5 * 60_000).toISOString(),
    });
    renderDialog();

    await screen.findByRole("combobox", { name: "Account" });
    expect(screen.queryByLabelText("Authenticator code")).not.toBeInTheDocument();
    expect(connectButton()).toBeEnabled();
  });

  it("warns outside the allowed hours and keeps Connect disabled", async () => {
    mockApi({ ...OPEN, hours: HOURS, hours_allow_now: false, local_time: "21:05", idle_minutes: 30 });
    renderDialog();

    expect(
      await screen.findByText("Allowed hours: Mon–Fri, 08:00–18:00 (Africa/Cairo) · now 21:05"),
    ).toBeInTheDocument();
    expect(screen.getByText("Terminals on this group are allowed only during its hours.")).toBeInTheDocument();
    expect(screen.getByText("Ends after 30 minutes without typing.")).toBeInTheDocument();
    expect(connectButton()).toBeDisabled();
  });

  it("shows a refusal and stays open", async () => {
    const user = userEvent.setup();
    mockApi(OPEN);
    renderDialog();

    await user.click(await screen.findByRole("button", { name: "Connect" }));
    const ws = lastSocket();
    await act(async () => {
      ws.open();
      ws.receive({ type: "refused", detail: "too_many_sessions" });
    });

    expect(screen.getByText("You have 10 terminals open. Close one first.")).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
    expect(connectButton()).toBeEnabled();
    expect(store.snapshot().sessions).toHaveLength(0);
  });

  it("shows a failed connection's text", async () => {
    const user = userEvent.setup();
    mockApi(OPEN);
    renderDialog();

    await user.click(await screen.findByRole("button", { name: "Connect" }));
    const ws = lastSocket();
    await act(async () => {
      ws.open();
      ws.receive({ type: "failed", detail: "key_refused" });
    });

    expect(screen.getByText(/refused the platform's key for this account/)).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("shows why the terminal access could not be read", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(403, "forbidden"));
    renderDialog();

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(connectButton()).toBeDisabled();
  });
  it("opens a terminal beside the shown tab when asked to", async () => {
    const user = userEvent.setup();
    mockApi(OPEN);
    renderDialog(true);
    act(() => void store.openLogs({ sources: [], settings: DEFAULT_SETTINGS }));

    await user.click(await screen.findByRole("button", { name: "Connect" }));
    await act(async () => {
      const ws = lastSocket();
      ws.open();
      ws.receive({ type: "accepted" });
    });

    const { sessions, shownIds, activeId } = store.snapshot();
    expect(shownIds).toEqual(sessions.map((s) => s.id));
    expect(shownIds).toHaveLength(2);
    expect(activeId).toBe(sessions[1].id);
    expect(push).toHaveBeenCalledWith("/sessions");
  });
});
