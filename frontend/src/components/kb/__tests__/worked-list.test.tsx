import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { WorkedList } from "@/components/kb/worked-list";
import type { KbWorked } from "@/lib/kb/api";

function worked(over: Partial<KbWorked> = {}): KbWorked {
  return {
    at: "2026-11-05T10:00:00Z",
    version: 2,
    evidence: "df shows **41%** used on /",
    server: "web-01",
    group: "staging",
    profile_name: "Ops",
    agent_session_id: "a1",
    ...over,
  };
}

describe("WorkedList", () => {
  it("shows the one session in which it worked", () => {
    render(<WorkedList worked={[worked()]} />);

    expect(screen.getByRole("heading", { name: "Worked once" })).toBeInTheDocument();
    const item = screen.getByRole("listitem");
    expect(item).toHaveTextContent("5 Nov 2026");
    expect(item).toHaveTextContent("web-01");
    expect(item).toHaveTextContent("version 2");
    // Plain text: the Markdown stays as it was written.
    expect(within(item).getByText("df shows **41%** used on /")).toBeInTheDocument();
    expect(within(item).getByRole("link", { name: "Open the chat" })).toHaveAttribute("href", "/assistant?session=a1");
  });

  it("counts the sessions and hides what the person may not see", () => {
    render(<WorkedList worked={[worked(), worked({ server: null, group: null, agent_session_id: null })]} />);

    expect(screen.getByRole("heading", { name: "Worked 2 times" })).toBeInTheDocument();
    const [first, second] = screen.getAllByRole("listitem");
    expect(within(first).getByRole("link", { name: "Open the chat" })).toBeInTheDocument();
    expect(within(second).queryByRole("link")).toBeNull();
    expect(second).not.toHaveTextContent("web-01");
    expect(second).toHaveTextContent("version 2");
  });
});
