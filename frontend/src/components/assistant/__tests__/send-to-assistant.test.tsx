import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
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

function renderButton(pieces: Piece[] = [PIECE], disabledReason: string | null = null) {
  render(
    <TerminalProvider>
      <Grab />
      <SendToAssistant pieces={() => pieces} disabledReason={disabledReason} />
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
});
