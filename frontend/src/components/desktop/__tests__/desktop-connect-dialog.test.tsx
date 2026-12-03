import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory } from "@/__tests__/helpers/stub-guacamole";
import { DesktopConnectDialog } from "@/components/desktop/desktop-connect-dialog";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import { ApiError, apiFetch } from "@/lib/api";
import { DEFAULT_SETTINGS } from "@/lib/logs/sources";
import type { DesktopSnapshot } from "@/lib/desktop/session";
import type { Server } from "@/lib/servers";
import type { DesktopAccess } from "@/lib/terminal/policy";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const SERVER = {
  id: "s-1",
  name: "win-1",
  os: "windows",
  group_id: "g-prod",
  group_name: "production",
  host_key_state: "pinned",
  can_connect_desktop: true,
} as Server;

const OPEN: DesktopAccess = {
  protocol: "rdp",
  accounts: [
    { id: "a-1", label: "CORP\\ops" },
    { id: "a-2", label: "Administrator" },
  ],
  require_reason: false,
  require_second_factor: false,
  second_factor_fresh_until: null,
  hours: null,
  hours_allow_now: true,
  local_time: null,
  idle_minutes: 15,
  clipboard: true,
  drive: false,
};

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

/** Answer desktop-access with `access` (or an error, or never), and the second-factor route with `code`. */
function mockApi(access: DesktopAccess | ApiError | null, code: ApiError | null = null) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/servers/s-1/desktop-access") {
      if (access instanceof ApiError) throw access;
      return access ?? new Promise(() => {});
    }
    if (path === "/server-groups/g-prod/second-factor") {
      if (code) throw code;
      return { fresh_until: "2026-11-29T10:10:00Z" };
    }
    throw new Error(`unexpected ${path}`);
  });
}

function renderDialog(beside?: boolean) {
  return render(
    <TerminalProvider createGuacClient={stubGuacFactory().factory}>
      <Grab />
      <DesktopConnectDialog server={SERVER} open onOpenChange={onOpenChange} beside={beside} />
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

describe("DesktopConnectDialog", () => {
  it("reads the server's desktop access, with Connect disabled meanwhile", () => {
    mockApi(null);
    renderDialog();

    expect(screen.getByRole("dialog", { name: "Connect desktop on win-1" })).toBeInTheDocument();
    expect(screen.getByText("Loading…")).toBeInTheDocument();
    expect(connectButton()).toBeDisabled();
    expect(vi.mocked(apiFetch)).toHaveBeenCalledWith("/servers/s-1/desktop-access");
  });

  it("shows the protocol, the recording and the group's switches", async () => {
    mockApi(OPEN);
    renderDialog();

    expect(await screen.findByText("RDP")).toBeInTheDocument();
    expect(screen.getByText("This desktop is recorded: the screen and the pointer, not the keys.")).toBeInTheDocument();
    expect(screen.getByText("Clipboard: on")).toBeInTheDocument();
    expect(screen.getByText("Shared drive: off")).toBeInTheDocument();
    expect(screen.getByText("Allowed hours: Any time")).toBeInTheDocument();
    expect(screen.getByText("Ends after 15 minutes without using the keyboard or mouse.")).toBeInTheDocument();
  });

  it("opens a desktop as the first account with the trimmed reason at the window's size and 96 DPI, then shows it", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("devicePixelRatio", 2);
    mockApi(OPEN);
    renderDialog();

    expect(await screen.findByRole("combobox", { name: "Account" })).toHaveTextContent("CORP\\ops");
    expect(screen.getByLabelText("Reason (optional)")).toHaveAttribute("maxLength", "500");
    expect(screen.queryByLabelText("Authenticator code")).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Reason (optional)"), "  patch  ");
    await user.click(connectButton());
    const ws = lastSocket();
    expect(ws.url).toMatch(/\/api\/ws\/desktop$/);
    act(() => ws.open());
    expect(ws.sent).toEqual([
      {
        type: "open",
        server_id: "s-1",
        account_id: "a-1",
        reason: "patch",
        width: window.innerWidth,
        height: window.innerHeight,
        // The display is shown at scale 1, so a high-DPI screen must not make Windows scale its workspace down.
        dpi: 96,
      },
    ]);
    expect(screen.getByRole("button", { name: "Connecting…" })).toBeDisabled();
    expect(push).not.toHaveBeenCalled();

    await act(async () => ws.receive({ type: "accepted" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(push).toHaveBeenCalledWith("/sessions");
    expect((store.snapshot().sessions[0] as DesktopSnapshot).info).toEqual({
      serverId: "s-1",
      serverName: "win-1",
      protocol: "rdp",
      accountId: "a-1",
      accountLabel: "CORP\\ops",
      reason: "patch",
    });
  });

  it("opens as another account picked, with no reason", async () => {
    const user = userEvent.setup();
    mockApi({ ...OPEN, protocol: "vnc" });
    renderDialog();

    expect(await screen.findByText("VNC")).toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "Account" }));
    await user.click(await screen.findByRole("option", { name: "Administrator" }));
    await user.click(connectButton());
    const ws = lastSocket();
    act(() => ws.open());
    expect(ws.sent).toMatchObject([{ account_id: "a-2", reason: null, dpi: 96 }]);
  });

  it("keeps Connect disabled while a required reason is empty", async () => {
    const user = userEvent.setup();
    mockApi({ ...OPEN, require_reason: true });
    renderDialog();

    const reason = await screen.findByLabelText("Reason (required)");
    expect(connectButton()).toBeDisabled();
    await user.type(reason, "   ");
    expect(connectButton()).toBeDisabled();
    await user.type(reason, "patch Tuesday");
    expect(connectButton()).toBeEnabled();
  });

  it("posts the code before it opens the socket", async () => {
    const user = userEvent.setup();
    mockApi({ ...OPEN, require_second_factor: true });
    renderDialog();

    const code = await screen.findByLabelText("Authenticator code");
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
    const hours = { days: [1, 2, 3, 4, 5], from: "08:00", to: "18:00", time_zone: "Africa/Cairo" };
    mockApi({ ...OPEN, hours, hours_allow_now: false, local_time: "21:05" });
    renderDialog();

    expect(
      await screen.findByText("Allowed hours: Mon–Fri, 08:00–18:00 (Africa/Cairo) · now 21:05"),
    ).toBeInTheDocument();
    expect(screen.getByText("Desktops on this group are allowed only during its hours.")).toBeInTheDocument();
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

    expect(screen.getByText("You have 10 terminals and desktops open. Close one first.")).toBeInTheDocument();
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
      ws.receive({ type: "failed", detail: "sign_in_refused" });
    });

    expect(screen.getByText("The server refused the account's password.")).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("says when the server has no desktop, with no Connect", async () => {
    mockApi(new ApiError(409, "desktop_off"));
    renderDialog();

    expect(
      await screen.findByText("This server has no desktop: add a desktop account, or a VNC port for a Linux server."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect" })).not.toBeInTheDocument();
  });

  it("shows why the desktop access could not be read", async () => {
    mockApi(new ApiError(403, "forbidden"));
    renderDialog();

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(connectButton()).toBeDisabled();
  });
  it("opens a desktop beside the shown tab when asked to", async () => {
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
