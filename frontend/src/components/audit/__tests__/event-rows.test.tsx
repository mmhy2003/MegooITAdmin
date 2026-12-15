import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { EventRows } from "@/components/audit/event-rows";
import { formatTime } from "@/components/profile/profile-page";
import type { AuditEvent } from "@/lib/audit/api";

const EVENT: AuditEvent = {
  seq: 41,
  time: "2026-12-01T09:00:00Z",
  actor: { type: "human", id: "u-ada", name: "Ada Admin", details: {} },
  on_behalf_of: null,
  action: "remote_session.started",
  category: "remote_session",
  target: { type: "server", id: "srv-db", name: "db-01" },
  context: {},
  source: { ip: "10.0.0.5", user_agent: null, auth_method: null, mfa: null },
  reason: null,
  change: null,
  result: "success",
  result_detail: null,
  risk_class: null,
  hash: "aa",
  prev_hash: "bb",
};

const AGENT: AuditEvent = {
  ...EVENT,
  seq: 42,
  actor: { type: "agent", id: "sess-1", name: "Disk helper", details: {} },
  action: "approval.proposed",
  category: "approval",
  result: "failure",
  risk_class: "destructive",
};

const SYSTEM: AuditEvent = {
  ...EVENT,
  seq: 43,
  actor: { type: "system", id: null, name: "collector", details: {} },
  action: "alert.fired",
  target: null,
  risk_class: "change",
};

function rowOf(text: string) {
  return screen.getByText(text).closest("tr") as HTMLElement;
}

describe("EventRows", () => {
  it("shows each event's time, actor, action, target, result and risk", () => {
    render(<EventRows events={[EVENT, AGENT, SYSTEM]} selected={null} onOpen={vi.fn()} onPerson={vi.fn()} />);
    for (const name of ["Time", "Actor", "Action", "Target", "Result", "Risk"]) {
      expect(screen.getByRole("columnheader", { name })).toBeInTheDocument();
    }
    const human = rowOf("remote_session.started");
    expect(within(human).getByText(formatTime(EVENT.time))).toBeInTheDocument();
    expect(within(human).getByText("Human")).toHaveClass("text-cyan-ink");
    expect(within(human).getByText("remote_session.started")).toHaveClass("font-mono");
    expect(within(human).getByText("db-01")).toBeInTheDocument();
    expect(within(human).getByText("server")).toBeInTheDocument();
    expect(within(human).getByText("Success")).toBeInTheDocument();

    const agent = rowOf("approval.proposed");
    expect(within(agent).getByText("AI agent")).toHaveClass("text-violet");
    expect(within(agent).getByText("Failure")).toBeInTheDocument();
    expect(within(agent).getByText("Destructive")).toHaveClass("text-pink-ink", "bg-pink/10");
    expect(within(rowOf("alert.fired")).getByText("System")).toBeInTheDocument();
  });

  it("colours each row's left border by its risk", () => {
    render(<EventRows events={[EVENT, AGENT, SYSTEM]} selected={null} onOpen={vi.fn()} onPerson={vi.fn()} />);
    expect(rowOf("remote_session.started")).toHaveClass("border-l-4", "border-transparent");
    expect(rowOf("approval.proposed")).toHaveClass("border-l-4", "border-pink");
    expect(rowOf("alert.fired")).toHaveClass("border-l-4", "border-amber");
  });

  it("marks the selected row", () => {
    render(<EventRows events={[EVENT, AGENT]} selected={42} onOpen={vi.fn()} onPerson={vi.fn()} />);
    expect(rowOf("approval.proposed")).toHaveAttribute("aria-selected", "true");
    expect(rowOf("remote_session.started")).toHaveAttribute("aria-selected", "false");
  });

  it("opens an event when its row is clicked", async () => {
    const onOpen = vi.fn();
    render(<EventRows events={[EVENT, AGENT]} selected={null} onOpen={onOpen} onPerson={vi.fn()} />);
    await userEvent.click(screen.getByText("approval.proposed"));
    expect(onOpen).toHaveBeenCalledWith(42);
  });

  it("narrows to a person when their name is clicked, without opening the event", async () => {
    const onOpen = vi.fn();
    const onPerson = vi.fn();
    render(<EventRows events={[EVENT, AGENT]} selected={null} onOpen={onOpen} onPerson={onPerson} />);
    await userEvent.click(screen.getByRole("button", { name: "Ada Admin" }));
    expect(onPerson).toHaveBeenCalledWith("u-ada");
    expect(onOpen).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Disk helper" })).not.toBeInTheDocument();
  });

  it("adds an extra column when asked", () => {
    render(
      <EventRows
        events={[EVENT]}
        selected={null}
        onOpen={vi.fn()}
        onPerson={vi.fn()}
        extraColumn={{ title: "Cost", cell: (e) => `#${e.seq}` }}
      />,
    );
    expect(screen.getByRole("columnheader", { name: "Cost" })).toBeInTheDocument();
    expect(within(rowOf("remote_session.started")).getByText("#41")).toBeInTheDocument();
  });
});
