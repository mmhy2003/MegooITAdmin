import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeIntersectionObserver, installIntersectionObserver } from "@/__tests__/helpers/intersection-observer";
import { ApprovalCard } from "@/components/assistant/approval-card";
import { resetViewReports } from "@/hooks/use-view-report";
import type { Proposal, Reader, ServerApproval, Step } from "@/lib/assistant/api";
import { ApiError } from "@/lib/api";

const reportViewed = vi.hoisted(() => vi.fn<(id: string) => Promise<void>>());

vi.mock("@/lib/assistant/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/assistant/api")>()),
  reportViewed,
}));

const READER: Reader = {
  may_approve: true,
  may_edit: true,
  may_reject: true,
  blocked_by: null,
  approvals_needed: 1,
  approvals_given: 0,
  code_needed: false,
};

function server(extra: Partial<ServerApproval> = {}): ServerApproval {
  return {
    approval_id: "a1",
    server_id: "s1",
    server_name: "web-1",
    state: "pending",
    approver: null,
    second_approver: null,
    rejected_by: null,
    reason: null,
    edited_by: null,
    expires_at: "2026-12-13T10:15:00Z",
    history: [],
    execution: null,
    ...extra,
  };
}

function step(extra: Partial<Step> = {}): Step {
  return {
    number: 1,
    kind: "command",
    command: "uptime",
    file_write: null,
    risk_class: "change",
    classification: null,
    flags: [],
    secret_names: [],
    secrets: [],
    editable: true,
    servers: [server()],
    ...extra,
  };
}

function proposal(extra: Partial<Proposal> = {}): Proposal {
  return {
    id: "p1",
    tool: "run_command",
    risk_class: "change",
    server_group_id: "g1",
    server_group_name: "Web",
    servers: ["web-1"],
    step_count: 1,
    state: "waiting",
    created_at: "2026-12-13T10:00:00Z",
    approvers: [],
    steps: [step()],
    reason: "See how long the server is up.",
    expected_effect: null,
    undo: null,
    agent_session_id: "as1",
    own_session: true,
    expires_at: "2026-12-13T10:15:00Z",
    reader: READER,
    session_person: "Ada",
    ...extra,
  };
}

const SECRET_STEP = step({
  command: "PGPASSWORD=$DB_PASSWORD psql -c 'select 1' && echo ${DB_PASSWORD} | wc -c",
  secret_names: ["db-password"],
  secrets: [{ name: "db-password", env_var: "DB_PASSWORD" }],
});

const DESTRUCTIVE = proposal({
  risk_class: "destructive",
  steps: [step({ command: "systemctl stop postgresql", risk_class: "destructive" })],
  reader: { ...READER, approvals_needed: 2, approvals_given: 1, code_needed: true },
});

function callbacks() {
  return {
    onApprove: vi.fn<(id: string, code: string | null) => Promise<unknown | null>>().mockResolvedValue(null),
    onEdit: vi.fn<(id: string, step: number, command: string) => Promise<unknown | null>>().mockResolvedValue(null),
    onReject: vi.fn<(id: string, reason: string) => Promise<unknown | null>>().mockResolvedValue(null),
  };
}

// Five minutes after the proposals here were made, ten before they expire; only the clock is fake.
const NOW = new Date("2026-12-13T10:05:00Z");

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
  resetViewReports();
  reportViewed.mockReset().mockResolvedValue(undefined);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function renderCard(p: Proposal, calls = callbacks()) {
  render(<ApprovalCard proposal={p} {...calls} />);
  return calls;
}

describe("ApprovalCard, a waiting change", () => {
  it("has the change's amber border and label", () => {
    renderCard(proposal());
    expect(screen.getByTestId("approval-card")).toHaveClass("border-amber");
    expect(screen.getByTestId("approval-card")).toHaveTextContent("Change");
  });

  it("marks each use of a step secret's variable in the command", () => {
    renderCard(proposal({ steps: [SECRET_STEP] }));
    const marks = [...screen.getByTestId("step-command").querySelectorAll("mark")].map((m) => m.textContent);
    expect(marks).toEqual(["$DB_PASSWORD", "${DB_PASSWORD}"]);
    expect(screen.getByTestId("step-command")).toHaveTextContent(SECRET_STEP.command!);
  });

  it("does not mark a longer variable that starts with the secret's", () => {
    renderCard(proposal({ steps: [{ ...SECRET_STEP, command: "echo $DB_PASSWORD_FILE" }] }));
    expect(screen.getByTestId("step-command").querySelectorAll("mark")).toHaveLength(0);
  });

  it("shows the servers, the secret names and the agent's reason", () => {
    renderCard(proposal({ servers: ["web-1", "web-2"], steps: [SECRET_STEP] }));
    const card = screen.getByTestId("approval-card");
    expect(card).toHaveTextContent("web-1");
    expect(card).toHaveTextContent("web-2");
    expect(screen.getByTestId("secret-chip")).toHaveTextContent("db-password");
    expect(card).toHaveTextContent("See how long the server is up.");
  });

  it("approves without a code", async () => {
    const calls = renderCard(proposal());
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(calls.onApprove).toHaveBeenCalledWith("p1", null);
  });

  it("edits a command and saves the edit", async () => {
    const calls = renderCard(proposal());
    await userEvent.click(screen.getByRole("button", { name: "Edit command" }));
    const box = screen.getByRole("textbox", { name: "Command of step 1" });
    expect(box).toHaveValue("uptime");
    await userEvent.clear(box);
    await userEvent.type(box, "uptime -p");
    await userEvent.click(screen.getByRole("button", { name: "Save edit" }));
    expect(calls.onEdit).toHaveBeenCalledWith("p1", 1, "uptime -p");
    expect(screen.queryByRole("textbox", { name: "Command of step 1" })).toBeNull();
  });

  it("opens a textarea for each editable step only", async () => {
    const steps = [step(), step({ number: 2, command: "df -h", editable: false })];
    renderCard(proposal({ steps, step_count: 2 }));
    await userEvent.click(screen.getByRole("button", { name: "Edit command" }));
    expect(screen.getByRole("textbox", { name: "Command of step 1" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Command of step 2" })).toBeNull();
  });

  it("says why an edited command is forbidden and keeps the old one", async () => {
    const calls = callbacks();
    calls.onEdit.mockResolvedValue(new ApiError(422, "invalid", { detail: { reason: "forbidden", rule: "rm_root" } }));
    renderCard(proposal(), calls);
    await userEvent.click(screen.getByRole("button", { name: "Edit command" }));
    const box = screen.getByRole("textbox", { name: "Command of step 1" });
    await userEvent.clear(box);
    await userEvent.type(box, "rm -rf /");
    await userEvent.click(screen.getByRole("button", { name: "Save edit" }));
    expect(screen.getByText("This command is forbidden (rm_root).")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByTestId("step-command")).toHaveTextContent("uptime");
  });

  it("does not offer Edit to a reader who may not edit", () => {
    renderCard(proposal({ reader: { ...READER, may_edit: false } }));
    expect(screen.queryByRole("button", { name: "Edit command" })).toBeNull();
  });

  it("rejects with a reason it requires and limits to 500 characters", async () => {
    const calls = renderCard(proposal());
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    const reason = screen.getByRole("textbox", { name: "Reason" });
    const confirm = screen.getByRole("button", { name: "Reject proposal" });
    expect(confirm).toBeDisabled();
    await userEvent.click(reason);
    await userEvent.paste("x".repeat(501));
    expect(confirm).toBeDisabled();
    await userEvent.clear(reason);
    await userEvent.type(reason, "Use uptime -p instead.");
    await userEvent.click(confirm);
    expect(calls.onReject).toHaveBeenCalledWith("p1", "Use uptime -p instead.");
  });

  it("says the proposal expired when an approval comes too late", async () => {
    const calls = callbacks();
    calls.onApprove.mockResolvedValue(new ApiError(409, "expired"));
    renderCard(proposal(), calls);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(screen.getByRole("alert")).toHaveTextContent("This proposal expired.");
  });

  it("says when it expires", () => {
    renderCard(proposal());
    const at = screen.getByTestId("approval-card").querySelector("time");
    expect(at).toHaveAttribute("datetime", "2026-12-13T10:15:00Z");
    expect(at?.parentElement).toHaveTextContent(/^Expires at /);
  });

  it("drops its buttons and says it expired once the deadline passes", () => {
    vi.useFakeTimers({ now: NOW });
    renderCard(proposal());
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(10 * 60_000));
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.getByTestId("approval-card")).toHaveTextContent("This proposal expired.");
    expect(screen.getByTestId("approval-card")).toHaveTextContent("Expired");
  });

  it("is expired at once when drawn after its deadline", () => {
    renderCard(proposal({ expires_at: "2026-12-13T10:00:00Z" }));
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.getByTestId("approval-card")).toHaveTextContent("This proposal expired.");
  });

  it("shows the detail of a refusal it has no text for", async () => {
    const calls = callbacks();
    calls.onApprove.mockResolvedValue(new ApiError(500, "boom"));
    renderCard(proposal(), calls);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(screen.getByRole("alert")).toHaveTextContent("boom");
  });
});

describe("ApprovalCard, the view report", () => {
  /** Show every observed element at more than half its height. */
  function showCards() {
    for (const observer of FakeIntersectionObserver.instances) {
      const entries = [...observer.observed].map(
        (target) => ({ target, isIntersecting: true, intersectionRatio: 0.6 }) as IntersectionObserverEntry,
      );
      act(() => observer.callback(entries, observer as unknown as IntersectionObserver));
    }
  }

  it("reports a waiting card on screen as viewed", () => {
    installIntersectionObserver();
    renderCard(proposal());
    const observed = FakeIntersectionObserver.instances.flatMap((o) => [...o.observed]);
    expect(observed).toEqual([screen.getByTestId("approval-card")]);
    showCards();
    expect(reportViewed).toHaveBeenCalledWith("p1");
  });

  it("does not report a lapsed card", () => {
    installIntersectionObserver();
    renderCard(proposal({ expires_at: "2026-12-13T10:00:00Z" }));
    showCards();
    expect(reportViewed).not.toHaveBeenCalled();
  });
});

describe("ApprovalCard, destructive under two approvers with codes", () => {
  it("is pink, asks a code and counts the approvals", () => {
    renderCard(DESTRUCTIVE);
    expect(screen.getByTestId("approval-card")).toHaveClass("border-pink");
    expect(screen.getByRole("textbox", { name: "Authenticator code" })).toBeInTheDocument();
    expect(screen.getByTestId("approval-card")).toHaveTextContent("1 of 2 approvals");
  });

  it("approves with the code", async () => {
    const calls = renderCard(DESTRUCTIVE);
    await userEvent.type(screen.getByRole("textbox", { name: "Authenticator code" }), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(calls.onApprove).toHaveBeenCalledWith("p1", "123456");
  });

  it("shows a wrong code at the input and stays open", async () => {
    const calls = callbacks();
    calls.onApprove.mockResolvedValue(new ApiError(401, "wrong_code"));
    renderCard(DESTRUCTIVE, calls);
    const input = screen.getByRole("textbox", { name: "Authenticator code" });
    await userEvent.type(input, "000000");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(input).toHaveAccessibleDescription("That code is wrong.");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
  });

  it("asks for the code before calling without one", async () => {
    const calls = renderCard(DESTRUCTIVE);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(calls.onApprove).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "Authenticator code" })).toHaveAccessibleDescription(
      "Enter the code from your authenticator.",
    );
  });
});

describe("ApprovalCard, a reader who may not approve", () => {
  it("tells an Operator who may approve and keeps Reject", () => {
    const reader = { ...READER, may_approve: false, may_edit: false, blocked_by: "not_an_approver" as const };
    renderCard(proposal({ reader }));
    expect(screen.getByText("Only the Owner or an Admin of Web can approve this.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.getByRole("button", { name: "Reject" })).toBeInTheDocument();
  });

  it("offers no Reject when the reader may not reject", () => {
    const reader = { ...READER, may_approve: false, may_reject: false, blocked_by: "not_an_approver" as const };
    renderCard(proposal({ reader }));
    expect(screen.queryByRole("button", { name: "Reject" })).toBeNull();
  });

  it("says the group does not count approvals from the session's person", () => {
    const reader = { ...READER, may_approve: false, blocked_by: "own_session_not_allowed" as const };
    renderCard(proposal({ reader }));
    expect(
      screen.getByText("Web does not count approvals from the person whose agent session proposed it."),
    ).toBeInTheDocument();
  });

  it("says another person must give the second approval", () => {
    const reader = { ...DESTRUCTIVE.reader, may_approve: false, blocked_by: "second_approver_needed" as const };
    renderCard({ ...DESTRUCTIVE, reader });
    expect(screen.getByText("You gave the first approval. Another person must give the second.")).toBeInTheDocument();
  });
});

describe("ApprovalCard, steps", () => {
  it("shows the diff of a file write", () => {
    const write = step({
      kind: "file_write",
      command: null,
      editable: false,
      file_write: {
        path: "/etc/app.conf",
        as_root: true,
        edits: [{ old: "port=80", new: "port=8080" }],
        content: null,
      },
    });
    renderCard(proposal({ tool: "write_file", steps: [write] }));
    const diff = screen.getByTestId("file-diff");
    expect(diff).toHaveTextContent("/etc/app.conf");
    expect(within(diff).getByText("port=80").closest("[data-kind]")).toHaveAttribute("data-kind", "del");
    expect(within(diff).getByText("port=8080").closest("[data-kind]")).toHaveAttribute("data-kind", "add");
  });

  it("shows both steps of a plan", () => {
    const steps = [step(), step({ number: 2, command: "df -h" })];
    renderCard(proposal({ steps, step_count: 2 }));
    const commands = screen.getAllByTestId("step-command").map((c) => c.textContent);
    expect(commands).toEqual(["uptime", "df -h"]);
    expect(screen.getByText("Step 2")).toBeInTheDocument();
  });

  it("shows who edited a command, with the before and after", () => {
    const history = [{ approval_id: "a0", command: "uptime", edited_by: null, created_at: "2026-12-13T10:00:00Z" }];
    const edited = step({ command: "uptime -p", servers: [server({ edited_by: "Ada", history })] });
    renderCard(proposal({ steps: [edited] }));
    expect(screen.getByText("Edited by Ada")).toBeInTheDocument();
    const diff = screen.getByTestId("edit-diff");
    expect(within(diff).getByText("uptime").closest("[data-kind]")).toHaveAttribute("data-kind", "del");
    expect(within(diff).getByText("uptime -p").closest("[data-kind]")).toHaveAttribute("data-kind", "add");
  });

  it("compares an edited command with the agent's own, the oldest of the history", () => {
    // The API gives the history newest first.
    const history = [
      { approval_id: "a1", command: "uptime -s", edited_by: "Ada", created_at: "2026-12-13T10:01:00Z" },
      { approval_id: "a0", command: "uptime", edited_by: null, created_at: "2026-12-13T10:00:00Z" },
    ];
    const edited = step({ command: "uptime -p", servers: [server({ edited_by: "Grace", history })] });
    renderCard(proposal({ steps: [edited] }));
    const diff = screen.getByTestId("edit-diff");
    expect(within(diff).getByText("uptime").closest("[data-kind]")).toHaveAttribute("data-kind", "del");
    expect(within(diff).queryByText("uptime -s")).toBeNull();
  });
});

describe("ApprovalCard, decided", () => {
  const DECIDED = { reader: { ...READER, may_approve: false, may_edit: false, may_reject: false } };

  it("says who approved it while it runs", () => {
    renderCard(proposal({ ...DECIDED, state: "approved", approvers: ["Ada", "Grace"] }));
    expect(screen.getByText("Approved by Ada, Grace, running")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("shows each server's exit status with its output behind Show output", async () => {
    const run = (name: string, exit: number, output: string) =>
      server({
        server_name: name,
        state: "executed",
        execution: {
          id: name,
          exit_status: exit,
          timed_out: false,
          error: null,
          output,
          truncated: false,
          duration_ms: 12,
        },
      });
    const steps = [step({ servers: [run("web-1", 0, "password=[REDACTED:DB_PASSWORD]"), run("web-2", 1, "no")] })];
    renderCard(proposal({ ...DECIDED, state: "run", servers: ["web-1", "web-2"], steps }));
    const results = screen.getAllByTestId("server-result");
    expect(results[0]).toHaveTextContent("web-1");
    expect(results[0]).toHaveTextContent("exit 0");
    expect(results[1]).toHaveTextContent("exit 1");
    expect(screen.queryByText(/REDACTED/)).toBeNull();
    await userEvent.click(within(results[0]).getByRole("button", { name: "Show output" }));
    expect(within(results[0]).getByTestId("server-output")).toHaveTextContent("password=[REDACTED:DB_PASSWORD]");
  });

  it("says who rejected it and why", () => {
    const steps = [step({ servers: [server({ state: "rejected", rejected_by: "Ada", reason: "Too risky." })] })];
    renderCard(proposal({ ...DECIDED, state: "rejected", steps }));
    expect(screen.getByTestId("approval-card")).toHaveTextContent("Rejected by Ada: Too risky.");
  });

  it.each([
    ["expired" as const, "This proposal expired."],
    ["withdrawn" as const, "The agent withdrew this proposal."],
  ])("shows %s without buttons", (state, text) => {
    renderCard(proposal({ ...DECIDED, state }));
    expect(screen.getByTestId("approval-card")).toHaveTextContent(text);
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });
});
