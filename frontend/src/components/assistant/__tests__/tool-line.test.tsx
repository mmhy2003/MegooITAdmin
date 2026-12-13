import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { BlockedLine, ToolLine } from "@/components/assistant/tool-line";
import type { ToolCallAsked, ToolContent } from "@/lib/assistant/api";

const CALL: ToolCallAsked = { id: "c1", name: "list_servers", arguments: { group: "web" } };

function answer(extra: Partial<ToolContent> = {}): ToolContent {
  return { call_id: "c1", tool: "list_servers", is_error: false, answer: { servers: ["web-1"] }, ...extra };
}

describe("ToolLine", () => {
  it("is one collapsed line naming the tool", () => {
    render(<ToolLine call={CALL} answer={answer()} />);
    const toggle = screen.getByRole("button", { name: /list_servers/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/"group"/)).toBeNull();
    expect(screen.queryByText(/web-1/)).toBeNull();
  });

  it("shows the arguments and the answer behind its toggle", async () => {
    render(<ToolLine call={CALL} answer={answer()} />);
    await userEvent.click(screen.getByRole("button", { name: /list_servers/ }));
    expect(screen.getByRole("button", { name: /list_servers/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("tool-arguments")).toHaveTextContent('"group": "web"');
    expect(screen.getByTestId("tool-answer")).toHaveTextContent('"web-1"');
  });

  it("says the call is running while it has no answer", async () => {
    render(<ToolLine call={CALL} answer={null} />);
    expect(screen.getByRole("button", { name: /list_servers/ })).toHaveTextContent("Running");
  });

  it("draws an error answer in pink", () => {
    render(<ToolLine call={CALL} answer={answer({ is_error: true, answer: "no such group" })} />);
    expect(screen.getByTestId("tool-line")).toHaveClass("text-pink-ink");
  });

  it("draws a fine answer without pink", () => {
    render(<ToolLine call={CALL} answer={answer()} />);
    expect(screen.getByTestId("tool-line")).not.toHaveClass("text-pink-ink");
  });
});

describe("BlockedLine", () => {
  it("is a pink line with the reason, the rule and the server", () => {
    const call = { id: "c2", name: "run_command", arguments: { command: "rm -rf /" } };
    render(<BlockedLine call={call} reason="This command is forbidden." rule="rm_root" server="web-1" />);
    const line = screen.getByTestId("blocked-line");
    expect(line).toHaveClass("text-pink-ink");
    expect(line).toHaveTextContent("run_command");
    expect(line).toHaveTextContent("This command is forbidden.");
    expect(line).toHaveTextContent("rm_root");
    expect(line).toHaveTextContent("web-1");
  });

  it("leaves out a missing rule and server", () => {
    const call = { id: "c2", name: "run_command", arguments: null };
    render(<BlockedLine call={call} reason="Blocked." rule={null} server={null} />);
    expect(screen.getByTestId("blocked-line")).toHaveTextContent(/^run_command.*Blocked\.$/);
  });
});
