import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { EVIDENCE_LIMIT_TEXT, SendToAssistant } from "@/components/assistant/send-to-assistant";
import { TerminalProvider, useTerminalStore } from "@/components/terminal/terminal-provider";
import type { EvidenceDraft } from "@/lib/assistant/chat";
import type { ChatTabSnapshot } from "@/lib/assistant/tab";
import type { TerminalStore } from "@/lib/terminal/store";

type Piece = Omit<EvidenceDraft, "id">;

const PIECE: Piece = {
  kind: "terminal",
  serverId: "id-web-1",
  serverName: "web-1",
  label: "Terminal as ops",
  text: "df -h\n/dev/sda1  20G",
  lines: 2,
  remoteSessionId: "r-1",
  alertId: null,
};
const ALERT: Piece = {
  kind: "alert",
  serverId: "id-web-1",
  serverName: "web-1",
  label: "Alert: Filesystem almost full",
  text: "",
  lines: 0,
  remoteSessionId: null,
  alertId: "al-1",
};

let push: ReturnType<typeof vi.fn>;
let store: TerminalStore;

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

function renderButton(pieces: Piece[] = [PIECE], disabledReason: string | null = null, label?: string) {
  render(
    <TerminalProvider>
      <Grab />
      <SendToAssistant pieces={() => pieces} disabledReason={disabledReason} label={label} />
    </TerminalProvider>,
  );
  return userEvent.setup();
}

function chats(): ChatTabSnapshot[] {
  return store.snapshot().sessions.filter((s): s is ChatTabSnapshot => s.kind === "chat");
}

function evidenceOf(id: string): EvidenceDraft[] {
  return store.chatTab(id)!.chat.snapshot().draft.evidence;
}

function openChats(...servers: string[]): string[] {
  const ids: string[] = [];
  act(() => {
    for (const name of servers) {
      const result = store.openChat({ about: { serverId: `id-${name}`, serverName: name } });
      if (result.ok) ids.push(result.id);
    }
  });
  return ids;
}

/** Opens a chat tab on agent session `id` and has its socket say the session has ended. */
function openEnded(id: string): string {
  let tabId = "";
  act(() => {
    const result = store.openChat({ sessionId: id });
    if (result.ok) tabId = result.id;
  });
  const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  act(() => {
    ws.open();
    ws.receive({
      type: "session",
      session: {
        id,
        user_id: "u1",
        agent_profile_id: "p1",
        profile_name: "Ops",
        backend: "litellm",
        model: "gpt-x",
        title: `Ended ${id}`,
        started_at: "2026-12-13T10:00:00Z",
        ended_at: "2026-12-13T11:00:00Z",
        turn_in_progress: false,
        input_tokens: 0,
        output_tokens: 0,
        cost_microusd: null,
        write_ups: [],
      },
      rows: [],
      proposals: [],
      open: [],
    });
  });
  return tabId;
}

beforeEach(() => {
  installFakeWebSocket();
  vi.mocked(usePathname).mockReturnValue("/sessions");
  push = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push, replace: vi.fn(), refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SendToAssistant", () => {
  it("opens a new chat tab holding the piece when no chat is open", async () => {
    const user = renderButton();
    await user.click(screen.getByRole("button", { name: "Send to assistant" }));

    const [tab] = chats();
    expect(chats()).toHaveLength(1);
    expect(evidenceOf(tab.id)).toEqual([{ ...PIECE, id: "e1" }]);
    expect(store.snapshot().activeId).toBe(tab.id);
    expect(push).not.toHaveBeenCalled();
  });

  it("adds the piece to the one open chat and shows it", async () => {
    const user = renderButton();
    const [id] = openChats("web-1");
    await user.click(screen.getByRole("button", { name: "Send to assistant" }));

    expect(chats()).toHaveLength(1);
    expect(evidenceOf(id)).toEqual([{ ...PIECE, id: "e1" }]);
    expect(store.snapshot().activeId).toBe(id);
  });

  it("offers the open chats by title when several are open, and adds the piece to the chosen one", async () => {
    const user = renderButton();
    const [first, second] = openChats("web-1", "db-1");
    await user.click(screen.getByRole("button", { name: "Send to assistant" }));

    const items = await screen.findAllByRole("menuitem");
    expect(items.map((item) => item.textContent)).toEqual(["About web-1", "About db-1"]);
    await user.click(screen.getByRole("menuitem", { name: "About db-1" }));

    expect(evidenceOf(second)).toHaveLength(1);
    expect(evidenceOf(first)).toEqual([]);
    expect(store.snapshot().activeId).toBe(second);
  });

  it("opens a new chat tab when the only open chat has ended, and leaves the ended one alone", async () => {
    const user = renderButton();
    const ended = openEnded("s1");
    expect(chats().map((c) => c.state)).toEqual(["ended"]);
    await user.click(screen.getByRole("button", { name: "Send to assistant" }));

    expect(chats()).toHaveLength(2);
    const fresh = chats()[1];
    expect(evidenceOf(fresh.id)).toEqual([{ ...PIECE, id: "e1" }]);
    expect(evidenceOf(ended)).toEqual([]);
    expect(store.snapshot().activeId).toBe(fresh.id);
  });

  it("does not offer ended chats", async () => {
    const user = renderButton();
    openEnded("s1");
    const [first, second] = openChats("web-1", "db-1");
    await user.click(screen.getByRole("button", { name: "Send to assistant" }));

    const items = await screen.findAllByRole("menuitem");
    expect(items.map((item) => item.textContent)).toEqual(["About web-1", "About db-1"]);
    await user.click(screen.getByRole("menuitem", { name: "About web-1" }));
    expect(evidenceOf(first)).toHaveLength(1);
    expect(evidenceOf(second)).toEqual([]);
  });

  it("is disabled over 200 lines", () => {
    renderButton([{ ...PIECE, text: "x\n".repeat(200) + "x", lines: 201 }]);
    expect(screen.getByRole("button", { name: "Send to assistant" })).toBeDisabled();
    expect(screen.getByText(EVIDENCE_LIMIT_TEXT)).toBeInTheDocument();
    expect(EVIDENCE_LIMIT_TEXT).toBe("Select at most 200 lines or 64 KiB");
  });

  it("is disabled over 64 KiB, counted in UTF-8 bytes", () => {
    // 32,769 two-byte characters: 65,538 bytes in 32,769 JavaScript characters.
    renderButton([{ ...PIECE, text: "é".repeat(32_769), lines: 1 }]);
    expect(screen.getByRole("button", { name: "Send to assistant" })).toBeDisabled();
    expect(screen.getByText(EVIDENCE_LIMIT_TEXT)).toBeInTheDocument();
  });

  it("is enabled at exactly 200 lines and 64 KiB", () => {
    renderButton([{ ...PIECE, text: "x".repeat(65_536), lines: 200 }]);
    expect(screen.getByRole("button", { name: "Send to assistant" })).toBeEnabled();
  });

  it("is disabled with the caller's reason", () => {
    renderButton([], "Select text in the terminal first");
    const button = screen.getByRole("button", { name: "Send to assistant" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", "Select text in the terminal first");
  });

  it("says so when the chat holds 5 pieces of evidence already, and adds nothing", async () => {
    const user = renderButton();
    const [id] = openChats("web-1");
    act(() => {
      for (let i = 0; i < 5; i++) store.chatTab(id)!.chat.addEvidence(PIECE);
    });
    await user.click(screen.getByRole("button", { name: "Send to assistant" }));

    expect(screen.getByRole("status")).toHaveTextContent("This chat holds 5 pieces of evidence already");
    expect(evidenceOf(id)).toHaveLength(5);
  });

  it("goes to Sessions when used outside it", async () => {
    vi.mocked(usePathname).mockReturnValue("/logs");
    const user = renderButton();
    await user.click(screen.getByRole("button", { name: "Send to assistant" }));

    expect(chats()).toHaveLength(1);
    expect(push).toHaveBeenCalledWith("/sessions");
  });

  it("carries the caller's label, and sends an alert whatever its text", async () => {
    const user = renderButton([{ ...ALERT, text: "x".repeat(70 * 1024), lines: 500 }], null, "Ask the assistant");
    const button = screen.getByRole("button", { name: "Ask the assistant" });
    expect(button).toBeEnabled();
    await user.click(button);

    const [tab] = chats();
    expect(evidenceOf(tab.id).map((e) => e.alertId)).toEqual(["al-1"]);
  });

  it("says so when the chat holds an alert already, and adds nothing", async () => {
    const user = renderButton([{ ...ALERT, alertId: "al-2" }]);
    const [id] = openChats("web-1");
    act(() => {
      store.chatTab(id)!.chat.addEvidence(ALERT);
    });
    await user.click(screen.getByRole("button", { name: "Send to assistant" }));

    expect(screen.getByRole("status")).toHaveTextContent("This chat holds an alert already");
    expect(evidenceOf(id).map((e) => e.alertId)).toEqual(["al-1"]);
    expect(push).not.toHaveBeenCalled();
  });
});
