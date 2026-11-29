import { act, render, renderHook, screen } from "@testing-library/react";
import { useEffect } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import {
  TerminalProvider, useOpenTerminalCount, useTerminals, useTerminalStore,
} from "@/components/terminal/terminal-provider";
import type { TerminalStore } from "@/lib/terminal/store";
import { stubFactory } from "@/lib/terminal/__tests__/stub-terminal";

let store: TerminalStore;

function Probe() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  const { sessions } = useTerminals();
  const count = useOpenTerminalCount();
  return (
    <>
      <p>{sessions.map((s) => `${s.info.serverName}:${s.state}`).join(",") || "none"}</p>
      <p>count {count}</p>
    </>
  );
}

function renderProvider() {
  return render(
    <TerminalProvider createTerminal={stubFactory().factory}>
      <Probe />
    </TerminalProvider>,
  );
}

/** Open a terminal on `name` that the socket accepts and opens. */
async function connect(name: string): Promise<FakeWebSocket> {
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
  return ws;
}

function unload(): Event {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event;
}

beforeEach(() => {
  installFakeWebSocket();
});

describe("TerminalProvider", () => {
  it("has no terminal, then the one opened", async () => {
    renderProvider();
    expect(screen.getByText("none")).toBeInTheDocument();
    await connect("web-1");
    expect(screen.getByText("web-1:connected")).toBeInTheDocument();
    expect(screen.getByText("count 1")).toBeInTheDocument();
  });

  it("gives a count of 0 outside the provider", () => {
    const { result } = renderHook(() => useOpenTerminalCount());
    expect(result.current).toBe(0);
  });

  it("refuses the store outside the provider", () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => {});
    expect(() => renderHook(() => useTerminalStore())).toThrow(/TerminalProvider/);
    quiet.mockRestore();
  });

  it("asks before a reload only while a terminal is connected", async () => {
    renderProvider();
    expect(unload().defaultPrevented).toBe(false);
    const ws = await connect("web-1");
    expect(unload().defaultPrevented).toBe(true);
    act(() => ws.drop(1000));
    expect(screen.getByText("web-1:ended")).toBeInTheDocument();
    expect(unload().defaultPrevented).toBe(false);
  });

  it("closes the sockets when it unmounts, and stops asking", async () => {
    const { unmount } = renderProvider();
    const first = await connect("web-1");
    const second = await connect("web-2");
    unmount();
    expect(first.closedByClient).toBe(true);
    expect(second.closedByClient).toBe(true);
    expect(unload().defaultPrevented).toBe(false);
  });
});
