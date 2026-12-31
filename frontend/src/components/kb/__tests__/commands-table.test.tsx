import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CommandsTable } from "@/components/kb/commands-table";
import type { KbCommand } from "@/lib/kb/api";

function command(n: number, over: Partial<KbCommand> = {}): KbCommand {
  return {
    execution_id: `x${n}`,
    server: "web-01",
    command: `echo ${n}`,
    exit_status: 0,
    error: null,
    timed_out: false,
    finished_at: "2026-11-05T10:00:00Z",
    linked_version: 1,
    audit_event: null,
    ...over,
  };
}

/** The texts of a command's cells: server, command, result, audit. */
function cells(text: string): (string | null)[] {
  const row = screen.getByText(text).closest("tr")!;
  return within(row)
    .getAllByRole("cell")
    .map((cell) => cell.textContent);
}

describe("CommandsTable", () => {
  it("links a command to its audit event only when the person may see it", () => {
    render(<CommandsTable commands={[command(1, { audit_event: 412 }), command(2)]} />);

    expect(screen.getByRole("heading", { name: "Commands that ran" })).toBeInTheDocument();
    expect(screen.getAllByRole("columnheader").map((head) => head.textContent)).toEqual([
      "Server",
      "Command",
      "Result",
      "Audit",
    ]);
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.getByRole("link", { name: "Open in the audit log" })).toHaveAttribute("href", "/audit?chain=412");
    expect(cells("echo 2")).toEqual(["web-01", "echo 2", "exit 0", "—"]);
  });

  it("says how each command ended", () => {
    render(
      <CommandsTable
        commands={[
          command(1),
          command(2, { exit_status: 3 }),
          command(3, { exit_status: null, timed_out: true }),
          command(4, { exit_status: null, timed_out: null, error: "connection lost" }),
          command(5, { exit_status: null, timed_out: null, finished_at: null }),
        ]}
      />,
    );

    expect([1, 2, 3, 4, 5].map((n) => cells(`echo ${n}`)[2])).toEqual([
      "exit 0",
      "exit 3",
      "timed out",
      "connection lost",
      "—",
    ]);
  });

  it("says so when the vault could not check a command's text", () => {
    render(<CommandsTable commands={[command(1, { command: null, audit_event: 412 })]} />);

    expect(cells("Not shown: the vault could not check this text.")).toEqual([
      "web-01",
      "Not shown: the vault could not check this text.",
      "exit 0",
      "Open in the audit log",
    ]);
  });

  it("folds more than 10 commands and opens them", async () => {
    const user = userEvent.setup();
    render(<CommandsTable commands={Array.from({ length: 12 }, (_, i) => command(i + 1))} />);

    expect(screen.getByText("echo 10")).toBeInTheDocument();
    expect(screen.queryByText("echo 11")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Show all 12 commands" }));

    expect(screen.getByText("echo 12")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows 10 commands without a fold", () => {
    render(<CommandsTable commands={Array.from({ length: 10 }, (_, i) => command(i + 1))} />);

    expect(screen.getByText("echo 10")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
