import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AgentMessage, PartialReply, UserMessage } from "@/components/assistant/message";
import type { TranscriptRow } from "@/lib/assistant/api";

const BASE = {
  author_id: "u1", tool_call_id: null, input_tokens: null, output_tokens: null, cost_microusd: null,
  created_at: "2026-12-13T09:00:00Z",
};

function userRow(text: string, evidence?: (TranscriptRow & { role: "user" })["content"]["evidence"]) {
  return { ...BASE, seq: 1, role: "user", content: { text, evidence } } as TranscriptRow & { role: "user" };
}

describe("UserMessage", () => {
  it("shows the person's text", () => {
    render(<UserMessage row={userRow("Why is **web-1** slow?")} />);
    // A person's words are shown as written, not as Markdown.
    expect(screen.getByText("Why is **web-1** slow?")).toBeInTheDocument();
  });

  it("shows its evidence blocks below the text", () => {
    const row = userRow("Look at this", [
      { kind: "terminal", server_id: "s1", server: "web-1", label: "Terminal selection", text: "load 9",
        lines: 1, redacted: 0, masked: 0 },
      { kind: "logs", server_id: "s2", server: "db-1", label: "nginx.service", text: "error", lines: 1,
        redacted: 1, masked: 0 },
    ]);
    render(<UserMessage row={row} />);
    const text = screen.getByText("Look at this");
    const blocks = screen.getAllByTestId("evidence-block");
    expect(blocks).toHaveLength(2);
    expect(blocks[0]).toHaveTextContent("Terminal selection");
    expect(blocks[1]).toHaveTextContent("nginx.service");
    expect(text.compareDocumentPosition(blocks[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe("AgentMessage", () => {
  it("draws its text as Markdown", () => {
    const { container } = render(<AgentMessage text={"The disk is **full**.\n\n- clean /tmp"} />);
    expect(container.querySelector("strong")).toHaveTextContent("full");
    expect(screen.getByRole("listitem")).toHaveTextContent("clean /tmp");
  });
});

describe("PartialReply", () => {
  it("shows the text as it is written with a Writing status", () => {
    render(<PartialReply text="Checking the" late={false} />);
    expect(screen.getByRole("status")).toHaveTextContent("Writing");
    expect(screen.getByTestId("partial-reply")).toHaveTextContent(/^Checking the/);
  });

  it("starts with an ellipsis when the chat joined late", () => {
    render(<PartialReply text="the disk" late />);
    expect(screen.getByTestId("partial-reply")).toHaveTextContent(/^…\s*the disk/);
  });
});
