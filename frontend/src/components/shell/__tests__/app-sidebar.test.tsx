import { act, render, screen, within } from "@testing-library/react";
import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory } from "@/__tests__/helpers/stub-guacamole";
import { AppSidebar } from "@/components/shell/app-sidebar";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import { SidebarProvider } from "@/components/ui/sidebar";
import type { TerminalStore } from "@/lib/terminal/store";
import { stubFactory } from "@/lib/terminal/__tests__/stub-terminal";

const approvals = vi.hoisted(() => ({ pending: 0 }));

vi.mock("@/components/approvals/approvals-provider", () => ({
  usePendingApprovals: () => approvals.pending,
}));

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
const approvalsItem = () => screen.getByRole("link", { name: "Approvals" }).closest("li")!;

describe("AppSidebar", () => {
  beforeEach(() => {
    approvals.pending = 0;
  });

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

  it("shows no number and no dot on Approvals when nothing waits", () => {
    approvals.pending = 0;
    renderSidebar();
    expect(within(approvalsItem()).queryByRole("status")).toBeNull();
    expect(screen.queryByTestId("approvals-dot")).toBeNull();
  });

  it("shows how many proposals wait on Approvals, in amber", () => {
    approvals.pending = 3;
    renderSidebar();
    const number = within(approvalsItem()).getByRole("status", { name: "3 proposals waiting for you" });
    expect(number).toHaveTextContent("3");
    expect(number).toHaveClass("bg-amber/20", "text-amber-ink");
  });

  it("says one proposal in the singular", () => {
    approvals.pending = 1;
    renderSidebar();
    expect(within(approvalsItem()).getByRole("status", { name: "1 proposal waiting for you" })).toHaveTextContent("1");
  });

  it("shows a dot on Approvals only when the sidebar is collapsed", () => {
    approvals.pending = 3;
    renderSidebar();
    const dot = within(approvalsItem()).getByTestId("approvals-dot");
    expect(dot).toHaveAttribute("aria-hidden", "true");
    expect(dot).toHaveClass("hidden", "group-data-[collapsible=icon]:block", "bg-amber");
    expect(screen.getByRole("link", { name: "Approvals" })).toContainElement(dot);
  });

  it("keeps the Sessions number apart from the Approvals number", async () => {
    approvals.pending = 3;
    renderWithTerminals();
    await connect("web-1");
    const item = screen.getByRole("link", { name: "Sessions" }).closest("li")!;
    expect(within(item).getByRole("status", { name: "1 open session" })).toHaveTextContent("1");
    expect(within(item).queryByTestId("approvals-dot")).toBeNull();
  });
});
