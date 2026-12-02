import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory, type StubGuacClient } from "@/__tests__/helpers/stub-guacamole";
import { ClipboardBox } from "@/components/desktop/clipboard-box";
import { TerminalProvider, useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { CLIPBOARD_MAX } from "@/lib/desktop/clipboard";
import type { TerminalStore } from "@/lib/terminal/store";

let store: TerminalStore;
let clients: StubGuacClient[];

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

function ActiveBox({ pasteRefused }: { pasteRefused: boolean }) {
  const { sessions, activeId } = useTerminals();
  const active = sessions.find((s) => s.id === activeId);
  return active?.kind === "desktop" ? <ClipboardBox snapshot={active} pasteRefused={pasteRefused} /> : null;
}

/** A connected RDP desktop whose group allows the clipboard, and its clipboard box. */
async function showBox({ pasteRefused = false } = {}): Promise<void> {
  const stub = stubGuacFactory();
  clients = stub.clients;
  render(
    <TerminalProvider createGuacClient={stub.factory}>
      <Grab />
      <ActiveBox pasteRefused={pasteRefused} />
    </TerminalProvider>,
  );
  let result!: Promise<unknown>;
  act(() => {
    result = store.openDesktop(
      { serverId: "s-1", serverName: "win-1", protocol: "rdp", accountId: "a-1", accountLabel: "ops", reason: null },
      { width: 1280, height: 720, dpi: 96 },
    );
  });
  const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({
      type: "opened",
      session_id: "r-1",
      protocol: "rdp",
      idle_seconds: 900,
      clipboard: true,
      drive: false,
    });
  });
  await act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

beforeEach(() => {
  installFakeWebSocket();
});

describe("ClipboardBox", () => {
  it("sends the typed text to the desktop's clipboard", async () => {
    const user = userEvent.setup();
    await showBox();
    await user.type(screen.getByRole("textbox", { name: "Clipboard text" }), "hello");
    await user.click(screen.getByRole("button", { name: "Send to desktop" }));
    expect(clients[0].clipboardStreams).toHaveLength(1);
    expect(clients[0].clipboardStreams[0].text()).toBe("hello");
    expect(clients[0].clipboardStreams[0].ended).toBe(true);
    expect(screen.getByRole("status")).toHaveTextContent("Sent to the desktop's clipboard.");
  });

  it("refuses text over 256 KiB", async () => {
    await showBox();
    fireEvent.change(screen.getByRole("textbox", { name: "Clipboard text" }), {
      target: { value: "a".repeat(CLIPBOARD_MAX + 1) },
    });
    expect(screen.getByRole("button", { name: "Send to desktop" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("This text is longer than 256 KiB, so it cannot be sent.");
  });

  it("shows the text the desktop last copied", async () => {
    await showBox();
    expect(screen.getByRole("textbox", { name: "Clipboard text" })).toHaveValue("");
    act(() => clients[0].remoteClipboard("from the server"));
    expect(screen.getByRole("textbox", { name: "Clipboard text" })).toHaveValue("from the server");
  });

  it("says a paste into the screen was too long", async () => {
    await showBox({ pasteRefused: true });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "The pasted text is longer than 256 KiB, so it was not sent.",
    );
  });

  it("says each use is audited, without its content", async () => {
    await showBox();
    expect(
      screen.getByText("Each use of the clipboard is audited with its direction and size, never its content."),
    ).toBeInTheDocument();
  });
});
