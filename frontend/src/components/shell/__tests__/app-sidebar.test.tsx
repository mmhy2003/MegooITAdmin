import { act, render, screen, within } from "@testing-library/react";
import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory } from "@/__tests__/helpers/stub-guacamole";
import { AppSidebar } from "@/components/shell/app-sidebar";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import { SidebarProvider } from "@/components/ui/sidebar";
import type { TerminalStore } from "@/lib/terminal/store";
import { stubFactory } from "@/lib/terminal/__tests__/stub-terminal";

function renderSidebar() {
  vi.mocked(usePathname).mockReturnValue("/servers");
  render(
    <SidebarProvider>
      <AppSidebar />
    </SidebarProvider>,
  );
}

let store: TerminalStore;

function GrabStore() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

function renderWithTerminals() {
  installFakeWebSocket();
  vi.mocked(usePathname).mockReturnValue("/servers");
  render(
    <TerminalProvider createTerminal={stubFactory().factory} createGuacClient={stubGuacFactory().factory}>
      <GrabStore />
      <SidebarProvider>
        <AppSidebar />
      </SidebarProvider>
    </TerminalProvider>,
  );
}

async function connect(name: string) {
  let result!: Promise<unknown>;
  act(() => {
    result = store.open({ serverId: `id-${name}`, serverName: name, account: "ops", reason: null });
  });
  const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({ type: "opened", session_id: `r-${name}`, idle_seconds: 900 });
  });
}

async function connectDesktop(name: string) {
  let result!: Promise<unknown>;
  const info = { serverId: `id-${name}`, serverName: name, protocol: "rdp" as const, accountId: "a-1" };
  act(() => {
    result = store.openDesktop({ ...info, accountLabel: "ops", reason: null }, { width: 1280, height: 720, dpi: 96 });
  });
  const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({ type: "opened", session_id: `r-${name}`, protocol: "rdp", idle_seconds: 900 });
  });
}

const badge = () => document.querySelector('[data-sidebar="menu-badge"]');

describe("AppSidebar", () => {
  it("shows 13 links under four labels inside the main navigation", () => {
    renderSidebar();
    const nav = within(screen.getByRole("navigation", { name: "Main" }));
    expect(nav.getAllByRole("link")).toHaveLength(13);
    for (const label of ["Operate", "Automate", "Manage", "Govern"]) {
      expect(nav.getByText(label)).toBeInTheDocument();
    }
  });

  it("marks the current page", () => {
    renderSidebar();
    expect(screen.getByRole("link", { name: "Servers" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Dashboard" })).not.toHaveAttribute("aria-current");
  });

  it("links the wordmark to the dashboard in the brand font", () => {
    renderSidebar();
    expect(screen.getByRole("link", { name: "MegooITAdmin" })).toHaveAttribute("href", "/");
    expect(screen.getByText("MegooITAdmin")).toHaveClass("font-brand");
  });

  it("counts the connected sessions on Sessions", async () => {
    renderWithTerminals();
    await connect("web-1");
    await connect("web-2");
    const item = screen.getByRole("link", { name: "Sessions" }).closest("li")!;
    expect(within(item).getByLabelText("2 open sessions")).toHaveTextContent("2");
  });

  it("counts a connected desktop with a connected terminal", async () => {
    renderWithTerminals();
    await connect("web-1");
    await connectDesktop("win-1");
    const item = screen.getByRole("link", { name: "Sessions" }).closest("li")!;
    expect(within(item).getByLabelText("2 open sessions")).toHaveTextContent("2");
  });

  it("shows no count without connected terminals", () => {
    renderWithTerminals();
    expect(badge()).toBeNull();
  });
});
