import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRouter, useSearchParams } from "next/navigation";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChainView } from "@/components/audit/chain-view";
import { formatTime } from "@/components/profile/profile-page";
import { ApiError } from "@/lib/api";
import type { AuditEvent, ChainItem, ChainNode, ChainOut, OutputOut } from "@/lib/audit/api";
import type { Reader } from "@/lib/audit/links";

const api = vi.hoisted(() => ({
  readChain: vi.fn<(seq: number) => Promise<ChainOut>>(),
  readEvent: vi.fn<(seq: number) => Promise<AuditEvent>>(),
  readOutput: vi.fn<(seq: number) => Promise<OutputOut>>(),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));

const AUDITOR: Reader = { role: "auditor", userId: "u-audrey" };

function event(seq: number, minute: number, action: string, extra: Partial<AuditEvent> = {}): AuditEvent {
  return {
    seq,
    time: `2026-12-01T02:${String(minute).padStart(2, "0")}:00Z`,
    actor: { type: "agent", id: "as-1", name: "Disk helper", details: {} },
    on_behalf_of: { id: "u-ada", name: "Ada Admin" },
    action,
    category: action.split(".")[0],
    target: null,
    context: { agent_session_id: "as-1" },
    source: { ip: null, user_agent: null, auth_method: null, mfa: null },
    reason: null,
    change: null,
    result: "success",
    result_detail: null,
    risk_class: null,
    hash: "aa",
    prev_hash: "bb",
    ...extra,
  };
}

const ADA = { type: "human", id: "u-ada", name: "Ada Admin", details: {} };
const SYSTEM = { type: "system", id: null, name: "Alerting", details: {} };

function line(e: AuditEvent): ChainItem {
  return { type: "event", event: e };
}

function node(n: ChainNode): ChainItem {
  return { type: "node", node: n };
}

/** The mockup's night on web-01: an alert, the session it was sent to, two proposals and one execution. */
const EXECUTION: ChainNode = {
  kind: "execution",
  id: "ex-1",
  title: "journalctl --vacuum-size=200M",
  status: "success",
  risk_class: "change",
  items: [
    line(event(30, 8, "execution.started", { actor: SYSTEM, on_behalf_of: null })),
    line(event(31, 9, "execution.finished", { actor: SYSTEM, on_behalf_of: null })),
  ],
};
const T1: ChainNode = {
  kind: "proposal",
  id: "tc-1",
  title: "journalctl --vacuum-size=200M",
  status: "ran",
  risk_class: "change",
  items: [
    line(event(20, 4, "approval.requested", { risk_class: "change" })),
    line(event(21, 6, "approval.granted", { actor: ADA, on_behalf_of: null })),
    node(EXECUTION),
  ],
};
const T2: ChainNode = {
  kind: "proposal",
  id: "tc-2",
  title: "rm -rf /var/cache/apt",
  status: "rejected",
  risk_class: "destructive",
  items: [
    line(event(40, 10, "approval.requested", { risk_class: "destructive" })),
    line(event(41, 11, "tool_call.rejected", { actor: ADA, on_behalf_of: null })),
  ],
};
const SESSION: ChainNode = {
  kind: "agent_session",
  id: "as-1",
  title: "Disk full on web-01",
  status: "open",
  risk_class: "destructive",
  items: [
    line(event(10, 2, "agent_session.started", { actor: ADA, on_behalf_of: null })),
    line(event(11, 3, "agent_message.sent")),
    node(T1),
    node(T2),
  ],
};
const INCIDENT: ChainOut = {
  root: {
    kind: "alert",
    id: "al-1",
    title: "Disk almost full on web-01",
    status: "resolved",
    risk_class: null,
    items: [
      line(event(1, 0, "alert.fired", { actor: SYSTEM, on_behalf_of: null, context: { alert_id: "al-1" } })),
      node(SESSION),
      line(event(50, 20, "alert.resolved", { actor: SYSTEM, on_behalf_of: null, context: { alert_id: "al-1" } })),
    ],
  },
  count: 11,
  first_time: "2026-12-01T02:00:00Z",
  last_time: "2026-12-01T02:20:00Z",
  truncated: false,
};

let replace: ReturnType<typeof vi.fn>;

function query(search: string) {
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
}

function lastAddress(): URLSearchParams {
  const [href] = replace.mock.lastCall as [string];
  expect(href.startsWith("/audit?")).toBe(true);
  return new URLSearchParams(href.slice("/audit?".length));
}

beforeEach(() => {
  replace = vi.fn();
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), replace, refresh: vi.fn() } as unknown as ReturnType<
    typeof useRouter
  >);
  query("view=timeline&chain=31");
  api.readChain.mockReset().mockResolvedValue(INCIDENT);
  api.readEvent.mockReset().mockImplementation((seq) => Promise.resolve(event(seq, 9, "execution.finished")));
  api.readOutput.mockReset();
});

describe("ChainView", () => {
  it("draws the alert, the session, its proposals and the execution in order", async () => {
    render(<ChainView seq={31} reader={AUDITOR} />);

    const nodes = await screen.findAllByTestId("chain-node");
    expect(api.readChain).toHaveBeenCalledWith(31);
    expect(nodes.map((n) => n.getAttribute("data-kind"))).toEqual([
      "alert",
      "agent_session",
      "proposal",
      "execution",
      "proposal",
    ]);
    const alert = nodes[0];
    expect(within(alert).getByRole("img", { name: "Alert" })).toBeInTheDocument();
    expect(within(alert).getByText("Disk almost full on web-01")).toBeInTheDocument();
    expect(within(alert).getByText("resolved")).toBeInTheDocument();
    const t2 = nodes[4];
    expect(within(t2).getByRole("img", { name: "Proposal" })).toBeInTheDocument();
    expect(within(t2).getByText("rm -rf /var/cache/apt")).toBeInTheDocument();
    expect(within(t2).getByText("rejected")).toBeInTheDocument();
    expect(within(t2).getByText("Destructive")).toBeInTheDocument();
    expect(within(nodes[3]).getByRole("img", { name: "Execution" })).toBeInTheDocument();

    const actions = screen.getAllByTestId("chain-line").map((l) => within(l).getByText(/^[a-z_]+\.[a-z_]+$/));
    expect(actions.map((a) => a.textContent)).toEqual([
      "alert.fired",
      "agent_session.started",
      "agent_message.sent",
      "approval.requested",
      "approval.granted",
      "execution.started",
      "execution.finished",
      "approval.requested",
      "tool_call.rejected",
      "alert.resolved",
    ]);
    const granted = screen.getAllByTestId("chain-line")[4];
    expect(within(granted).getByText(formatTime("2026-12-01T02:06:00Z"))).toBeInTheDocument();
    expect(within(granted).getByText("Human")).toBeInTheDocument();
    expect(within(granted).getByText("Ada Admin")).toBeInTheDocument();
  });

  it("counts the lines it draws, and gives the first and last time", async () => {
    render(<ChainView seq={31} reader={AUDITOR} />);

    await screen.findAllByTestId("chain-line");
    expect(screen.getAllByTestId("chain-line")).toHaveLength(10);
    expect(screen.getByText("10 events")).toBeInTheDocument();
    const [first, last] = [formatTime("2026-12-01T02:00:00Z"), formatTime("2026-12-01T02:20:00Z")];
    expect(screen.getByText(`From ${first} to ${last}`)).toBeInTheDocument();
    expect(screen.queryByText("Showing the earliest 2,000 events")).not.toBeInTheDocument();
  });

  it("says when the chain was cut at its earliest 2,000 events", async () => {
    api.readChain.mockResolvedValue({ ...INCIDENT, count: 2400, truncated: true });
    render(<ChainView seq={31} reader={AUDITOR} />);

    expect(await screen.findByText("Showing the earliest 2,000 events")).toBeInTheDocument();
  });

  it("collapses a node and opens it again", async () => {
    const user = userEvent.setup();
    render(<ChainView seq={31} reader={AUDITOR} />);

    const toggle = await screen.findByRole("button", { name: "Collapse journalctl --vacuum-size=200M proposal" });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    await user.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("approval.granted")).not.toBeInTheDocument();
    expect(screen.queryByText("execution.finished")).not.toBeInTheDocument();
    expect(screen.getByText("tool_call.rejected")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Expand journalctl --vacuum-size=200M proposal" }));
    expect(screen.getByText("execution.finished")).toBeInTheDocument();
  });

  it("opens the event panel over the chain when a line is clicked", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<ChainView seq={31} reader={AUDITOR} />);

    await user.click((await screen.findAllByTestId("chain-line"))[4]);
    const address = lastAddress();
    expect(address.get("event")).toBe("21");
    expect(address.get("chain")).toBe("31");
    expect(address.get("view")).toBe("timeline");

    query("view=timeline&chain=31&event=21");
    rerender(<ChainView seq={31} reader={AUDITOR} />);
    expect(await within(await screen.findByRole("dialog")).findByText("Event 21")).toBeInTheDocument();
    expect(api.readEvent).toHaveBeenCalledWith(21);
  });

  it("goes back to the Timeline, keeping the view", async () => {
    query("view=ai&chain=31");
    const user = userEvent.setup();
    render(<ChainView seq={31} reader={AUDITOR} />);

    await user.click(await screen.findByRole("button", { name: "Back to the Timeline" }));
    expect(replace).toHaveBeenCalledWith("/audit?view=ai", { scroll: false });
  });

  it("says when the event has no chain", async () => {
    api.readChain.mockResolvedValue({ root: null, count: 0, first_time: null, last_time: null, truncated: false });
    render(<ChainView seq={31} reader={AUDITOR} />);

    expect(await screen.findByText("This event has no chain")).toBeInTheDocument();
    expect(screen.queryByTestId("chain-node")).not.toBeInTheDocument();
  });

  it("says when the event does not exist or may not be seen", async () => {
    api.readChain.mockRejectedValue(new ApiError(404, "not_found"));
    render(<ChainView seq={31} reader={AUDITOR} />);

    expect(await screen.findByText("This event does not exist or you may not see it")).toBeInTheDocument();
  });
});
