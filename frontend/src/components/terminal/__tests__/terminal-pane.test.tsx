import { act, render, screen, within } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { TerminalPane } from "@/components/terminal/terminal-pane";
import { TerminalProvider, useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { stubFactory } from "@/lib/terminal/__tests__/stub-terminal";
import type { TerminalStore } from "@/lib/terminal/store";

let store: TerminalStore;

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

/** The pane of the active terminal, as the Sessions page shows it. */
function ActivePane() {
  const { sessions, activeId } = useTerminals();
  const active = sessions.find((s) => s.id === activeId);
  return active ? <TerminalPane key={active.id} snapshot={active} /> : null;
}

function renderPane() {
  return render(
    <TerminalProvider createTerminal={stubFactory().factory}>
      <Grab />
      <ActivePane />
    </TerminalProvider>,
  );
}

/** Open a terminal on web-1 that the socket accepts and opens. */
async function connect(): Promise<FakeWebSocket> {
  let result!: Promise<unknown>;
  act(() => {
    result = store.open({ serverId: "id-web-1", serverName: "web-1", account: "ops", reason: null });
  });
  const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({ type: "opened", session_id: "r-1", idle_seconds: 900 });
  });
  return ws;
}

beforeEach(() => {
  installFakeWebSocket();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("TerminalPane", () => {
  it("says in the info bar that a connected terminal is recorded", async () => {
    renderPane();
    await connect();
    expect(within(screen.getByRole("region", { name: "Session" })).getByText("Recorded")).toBeInTheDocument();
  });

  it("says while an Owner watches, and stops saying it when they leave", async () => {
    renderPane();
    const ws = await connect();
    expect(screen.queryByText("An Owner is watching this session.")).not.toBeInTheDocument();

    act(() => ws.receive({ type: "watchers", count: 1 }));
    expect(screen.getByRole("status")).toHaveTextContent("An Owner is watching this session.");

    act(() => ws.receive({ type: "watchers", count: 0 }));
    expect(screen.queryByText("An Owner is watching this session.")).not.toBeInTheDocument();
  });

  it("says an Owner ended the session, with their note", async () => {
    renderPane();
    const ws = await connect();
    act(() =>
      ws.receive({ type: "ended", reason: "terminated", exit_status: null, duration_seconds: 7, note: "Maintenance" }),
    );

    const overlay = screen.getByRole("alertdialog", { name: "Session ended" });
    expect(within(overlay).getByText("An Owner ended this session.")).toBeInTheDocument();
    expect(within(overlay).getByText("Note: Maintenance")).toBeInTheDocument();
  });

  it("shows no note when an Owner ended the session without one", async () => {
    renderPane();
    const ws = await connect();
    act(() => ws.receive({ type: "ended", reason: "terminated", exit_status: null, duration_seconds: 7 }));

    const overlay = screen.getByRole("alertdialog", { name: "Session ended" });
    expect(within(overlay).getByText("An Owner ended this session.")).toBeInTheDocument();
    expect(within(overlay).queryByText(/^Note:/)).not.toBeInTheDocument();
  });
});
