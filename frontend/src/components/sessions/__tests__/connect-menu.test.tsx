import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { server } from "@/components/dashboard/__tests__/fixtures";
import { ConnectMenu } from "@/components/sessions/connect-menu";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import { apiFetch } from "@/lib/api";
import { CHAT_TABS_FULL_TEXT, type ChatTabSnapshot } from "@/lib/assistant/tab";
import { DEFAULT_SETTINGS } from "@/lib/logs/sources";
import type { LogTabSnapshot } from "@/lib/logs/tab";
import type { Server } from "@/lib/servers";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const A = "6f1c2a8e-4b3d-4e5f-9a0b-1c2d3e4f5a6b";
/** A Linux server with a terminal, a VNC desktop and logs. */
const WEB_01 = server("web-01", null, {
  id: A,
  connection_settings: { username: "megoo", terminal_accounts: ["ops"] },
  can_view_logs: true,
  desktop_protocol: "vnc",
  desktop_account_count: 1,
  can_connect_desktop: true,
});

let push: ReturnType<typeof vi.fn>;
let store: TerminalStore;

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

function renderMenu(target: Server = WEB_01, onDialogChange?: (open: boolean) => void) {
  render(
    <TerminalProvider>
      <Grab />
      <ConnectMenu server={target} variant="connect" onDialogChange={onDialogChange} />
    </TerminalProvider>,
  );
  return userEvent.setup();
}

async function openMenu(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Connect" }));
  return (await screen.findAllByRole("menuitem")).map((item) => item.textContent);
}

beforeEach(() => {
  installFakeWebSocket();
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === `/servers/${A}/log-units`) return { status: "ok", units: [], truncated: false };
    // The connect dialogs read their policy; they stay on Loading… here.
    return new Promise(() => {});
  });
  push = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push, replace: vi.fn(), refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ConnectMenu", () => {
  it("offers a terminal, the desktop, the logs the person may open and the assistant", async () => {
    const user = renderMenu();
    expect(await openMenu(user)).toEqual(["Terminal", "Desktop", "Logs", "Assistant"]);
  });

  it.each<[string, Partial<Server>, string[]]>([
    ["only a terminal", { can_view_logs: false, can_connect_desktop: false }, ["Terminal", "Assistant"]],
    ["only the logs", { can_connect: false, can_connect_desktop: false }, ["Logs", "Assistant"]],
    ["only the desktop", { can_connect: false, can_view_logs: false }, ["Desktop", "Assistant"]],
  ])("offers %s by the grants held", async (_name, extra, items) => {
    const user = renderMenu({ ...WEB_01, ...extra });
    expect(await openMenu(user)).toEqual(items);
  });

  it.each<[string, Partial<Server>, string]>([
    ["no desktop account", { desktop_account_count: 0 }, "Needs a desktop account"],
    ["an RDP certificate not pinned", { os: "windows", desktop_protocol: "rdp", host_key_state: "not_pinned" },
      "Needs a pinned certificate"],
  ])("shows Desktop disabled, with why, for %s", async (_name, extra, reason) => {
    const user = renderMenu({ ...WEB_01, ...extra });
    await openMenu(user);
    const desktop = screen.getByRole("menuitem", { name: new RegExp(`^Desktop`) });
    expect(desktop).toHaveAttribute("aria-disabled", "true");
    expect(desktop).toHaveTextContent(reason);
    await user.click(desktop);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens the terminal dialog from Terminal, and tells the page while it is open", async () => {
    const onDialogChange = vi.fn();
    const user = renderMenu(WEB_01, onDialogChange);
    await openMenu(user);
    await user.click(screen.getByRole("menuitem", { name: "Terminal" }));
    expect(await screen.findByRole("dialog", { name: "Connect to web-01" })).toBeInTheDocument();
    expect(onDialogChange).toHaveBeenLastCalledWith(true);

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onDialogChange).toHaveBeenLastCalledWith(false);
  });

  it("opens the desktop dialog from Desktop", async () => {
    const user = renderMenu();
    await openMenu(user);
    await user.click(screen.getByRole("menuitem", { name: "Desktop" }));
    expect(await screen.findByRole("dialog", { name: "Connect desktop on web-01" })).toBeInTheDocument();
  });

  it("opens a log tab of the journal added from Logs, then goes to Sessions", async () => {
    const onDialogChange = vi.fn();
    const user = renderMenu(WEB_01, onDialogChange);
    await openMenu(user);
    await user.click(screen.getByRole("menuitem", { name: "Logs" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(onDialogChange).toHaveBeenLastCalledWith(true);

    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onDialogChange).toHaveBeenLastCalledWith(false);
    const [tab] = store.snapshot().sessions as LogTabSnapshot[];
    expect(tab.kind).toBe("logs");
    expect(tab.view).toEqual({
      sources: [{ kind: "journal", server_id: A, unit: null, priority: null, this_boot: false }],
      settings: DEFAULT_SETTINGS,
    });
    expect(store.snapshot().shownIds).toEqual([tab.id]);
    expect(push).toHaveBeenCalledWith("/sessions");
  });

  it("says so when five log tabs are open already, and stays", async () => {
    const user = renderMenu();
    act(() => {
      for (let i = 0; i < 5; i++) store.openLogs({ sources: [], settings: DEFAULT_SETTINGS });
    });
    await openMenu(user);
    await user.click(screen.getByRole("menuitem", { name: "Logs" }));
    await user.click(await screen.findByRole("button", { name: "Add" }));

    expect(screen.getByRole("alert")).toHaveTextContent("Five log tabs are open already. Close one first.");
    expect(store.snapshot().sessions).toHaveLength(5);
    expect(push).not.toHaveBeenCalled();
  });

  it("opens a chat about the server from Assistant, then goes to Sessions", async () => {
    const user = renderMenu();
    await openMenu(user);
    await user.click(screen.getByRole("menuitem", { name: "Assistant" }));

    const [tab] = store.snapshot().sessions as ChatTabSnapshot[];
    expect(tab).toMatchObject({ kind: "chat", title: "About web-01", about: { serverId: A, serverName: "web-01" } });
    expect(store.snapshot().shownIds).toEqual([tab.id]);
    expect(push).toHaveBeenCalledWith("/sessions");
  });

  it("says so when five chat tabs are open already, and stays", async () => {
    const user = renderMenu();
    act(() => {
      for (let i = 0; i < 5; i++) store.openChat({});
    });
    await openMenu(user);
    await user.click(screen.getByRole("menuitem", { name: "Assistant" }));

    expect(screen.getByRole("alert")).toHaveTextContent(CHAT_TABS_FULL_TEXT);
    expect(store.snapshot().sessions).toHaveLength(5);
    expect(push).not.toHaveBeenCalled();
  });

  it("shows no Connect button when nothing can be opened", () => {
    renderMenu({ ...WEB_01, can_connect: false, can_view_logs: false, can_connect_desktop: false });
    expect(screen.queryByRole("button", { name: "Connect" })).not.toBeInTheDocument();
  });

  describe("variant plus", () => {
    function renderPlus(target: Server | null) {
      render(
        <TerminalProvider>
          <Grab />
          <ConnectMenu server={target} variant="plus" />
        </TerminalProvider>,
      );
      return userEvent.setup();
    }

    async function openPlus(user: ReturnType<typeof userEvent.setup>) {
      await user.click(screen.getByRole("button", { name: "Open beside" }));
      return (await screen.findAllByRole("menuitem")).map((item) => item.textContent);
    }

    it("offers what can be opened on the server, then another server", async () => {
      const user = renderPlus(WEB_01);
      expect(await openPlus(user)).toEqual(["Terminal", "Desktop", "Logs", "Assistant", "Another server…"]);
      expect(screen.getByText("On web-01")).toBeInTheDocument();
      expect(screen.getByRole("menuitem", { name: "Another server…" })).toHaveAttribute("href", "/servers");
    });

    it("offers only another server when there is no server", async () => {
      const user = renderPlus(null);
      expect(await openPlus(user)).toEqual(["Another server…"]);
      expect(screen.queryByText(/^On /)).not.toBeInTheDocument();
    });

    it("opens a log tab from Logs beside the one shown", async () => {
      const user = renderPlus(WEB_01);
      act(() => void store.openLogs({ sources: [], settings: DEFAULT_SETTINGS }));
      await openPlus(user);
      await user.click(screen.getByRole("menuitem", { name: "Logs" }));
      await user.click(await screen.findByRole("button", { name: "Add" }));

      const { sessions, shownIds, activeId } = store.snapshot();
      expect(sessions).toHaveLength(2);
      expect(shownIds).toEqual([sessions[0].id, sessions[1].id]);
      expect(activeId).toBe(sessions[1].id);
    });

    it("opens a chat from Assistant beside the one shown", async () => {
      const user = renderPlus(WEB_01);
      act(() => void store.openLogs({ sources: [], settings: DEFAULT_SETTINGS }));
      await openPlus(user);
      await user.click(screen.getByRole("menuitem", { name: "Assistant" }));

      const { sessions, shownIds, activeId } = store.snapshot();
      expect(sessions.map((s) => s.kind)).toEqual(["logs", "chat"]);
      expect(shownIds).toEqual([sessions[0].id, sessions[1].id]);
      expect(activeId).toBe(sessions[1].id);
    });
  });
});
