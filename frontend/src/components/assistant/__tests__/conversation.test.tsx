import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { Conversation } from "@/components/assistant/conversation";
import type {
  Proposal,
  ProposalSummary,
  Reader,
  SessionHeader,
  Step,
  TranscriptRow,
  WriteUp,
} from "@/lib/assistant/api";
import { Chat } from "@/lib/assistant/chat";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const HEADER: SessionHeader = {
  id: "s1",
  user_id: "u1",
  agent_profile_id: "p1",
  profile_name: "Ops",
  backend: "litellm",
  model: "gpt-x",
  title: "Disk on web-1",
  started_at: "2026-12-13T10:00:00Z",
  ended_at: null,
  turn_in_progress: false,
  input_tokens: 1200,
  output_tokens: 340,
  cost_microusd: 12300,
  write_ups: [],
};

const BASE = {
  author_id: null,
  tool_call_id: null,
  input_tokens: null,
  output_tokens: null,
  cost_microusd: null,
  created_at: "2026-12-13T10:00:00Z",
};

const USER_ROW: TranscriptRow = { ...BASE, seq: 1, role: "user", author_id: "u1", content: { text: "Check disk" } };
const AGENT_ROW: TranscriptRow = {
  ...BASE,
  seq: 2,
  role: "assistant",
  content: {
    text: "Looking at the servers.",
    tool_calls: [
      { id: "c1", name: "list_servers", arguments: {} },
      { id: "c2", name: "run_command", arguments: { command: "rm -rf /" } },
      { id: "c3", name: "run_command", arguments: { command: "df -h" } },
    ],
  },
};
const LIST_ROW: TranscriptRow = {
  ...BASE,
  seq: 3,
  role: "tool",
  content: { call_id: "c1", tool: "list_servers", is_error: false, answer: [{ name: "web-1" }] },
};
const BLOCKED_ROW: TranscriptRow = {
  ...BASE,
  seq: 4,
  role: "tool",
  content: {
    call_id: "c2",
    tool: "run_command",
    is_error: true,
    answer: { outcome: "blocked", reason: "This command is forbidden.", rule: "rm_root", server: "web-1" },
  },
};
const NOTE_ROW: TranscriptRow = {
  ...BASE,
  seq: 5,
  role: "system",
  content: { event: "turn_stopped", reason: null },
};

const GIVEN_ROW: TranscriptRow = {
  ...BASE,
  seq: 2,
  role: "system",
  content: {
    event: "knowledge_given",
    reason: null,
    entries: [
      { entry_id: "e1", version: 2, type: "resolution", title: "Disk full", state: "verified", servers: ["web-1"] },
    ],
  },
};
const WRITE_UP: WriteUp = {
  id: "w1",
  state: "done",
  reason: null,
  attempt: 1,
  started_at: "2026-12-13T10:20:00Z",
  finished_at: "2026-12-13T10:21:00Z",
  entry_id: "e2",
  entry_title: "Logs filled the disk",
  entry_version: 1,
  input_tokens: 900,
  output_tokens: 120,
  cost_microusd: 4200,
};

const READER: Reader = {
  may_approve: true,
  may_edit: true,
  may_reject: true,
  blocked_by: null,
  approvals_needed: 1,
  approvals_given: 0,
  code_needed: false,
};

function step(extra: Partial<Step> = {}): Step {
  return {
    number: 1,
    kind: "command",
    command: "df -h",
    file_write: null,
    risk_class: "change",
    classification: null,
    flags: [],
    secret_names: [],
    secrets: [],
    editable: true,
    servers: [
      {
        approval_id: "a1",
        server_id: "srv1",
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
      },
    ],
    ...extra,
  };
}

function proposal(extra: Partial<Proposal> = {}): Proposal {
  return {
    id: "pr1",
    tool: "run_command",
    risk_class: "change",
    server_group_id: "g1",
    server_group_name: "Web",
    servers: ["web-1"],
    step_count: 1,
    state: "waiting",
    created_at: "2026-12-13T10:01:00Z",
    approvers: [],
    steps: [step()],
    reason: "See the free space.",
    expected_effect: null,
    undo: null,
    agent_session_id: "s1",
    own_session: true,
    expires_at: "2026-12-13T10:16:00Z",
    reader: READER,
    session_person: "Ada",
    ...extra,
  };
}

/** A waiting proposal answered at call c3 by a later tool row. */
const CARD_ROW: TranscriptRow = {
  ...BASE,
  seq: 6,
  role: "tool",
  tool_call_id: "pr1",
  content: { call_id: "c3", tool: "run_command", is_error: false, answer: { outcome: "pending" } },
};

const ME = {
  user: { id: "u1", name: "Ada", email: "ada@example.com", platform_role: null },
  password_changed_at: "2026-01-01T00:00:00Z",
  totp_confirmed_at: null,
  recovery_codes_left: 0,
  grants: [],
};

const SECRET_LIKE = { detail: { reason: "secret_like", findings: [{ kind: "token", start: 4, end: 44 }] } };

type Route = { method: string; path: string; status: number; body: unknown };

let routes: Route[] = [];
const fetchMock = vi.fn();

function route(method: string, path: string, body: unknown, status = 200) {
  routes.unshift({ method, path, status, body });
}

function calls(method: string, path: string): Record<string, unknown>[] {
  return fetchMock.mock.calls
    .filter(([url, init]) => url === `/api${path}` && ((init as RequestInit)?.method ?? "GET") === method)
    .map(([, init]) => ((init as RequestInit).body ? JSON.parse((init as RequestInit).body as string) : {}));
}

function latest(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

let chat: Chat | null = null;

beforeEach(() => {
  // Before the proposals here expire, as cards count down to their expiry; only the clock is fake.
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-13T10:05:00Z") });
  installFakeWebSocket();
  routes = [];
  route("GET", "/auth/me", ME);
  route("GET", "/server-groups", []);
  route("GET", "/servers", []);
  route("GET", "/agent-sessions/profiles", [{ id: "p1", name: "Ops", model: "gpt-x" }]);
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const found = routes.find((r) => `/api${r.path}` === url && r.method === method);
    const headers = { "content-type": "application/json" };
    if (found === undefined) return Promise.resolve(new Response(JSON.stringify({ detail: "x" }), { status: 404 }));
    return Promise.resolve(new Response(JSON.stringify(found.body), { status: found.status, headers }));
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  chat?.dispose();
  chat = null;
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

type Options = { place?: "page" | "tab"; readOnly?: boolean; onOpenInSessions?: () => void; at?: string };

function renderNew(options: Options = {}) {
  chat = new Chat();
  render(<Conversation chat={chat} place={options.place ?? "page"} readOnly={options.readOnly ?? false} />);
  return { chat, user: userEvent.setup() };
}

/** A conversation on session s1, which the socket has shown. */
function renderOn(
  options: Options & {
    header?: Partial<SessionHeader>;
    rows?: TranscriptRow[];
    proposals?: ProposalSummary[];
    open?: Proposal[];
  } = {},
) {
  chat = new Chat({ sessionId: "s1" });
  render(
    <Conversation
      chat={chat}
      place={options.place ?? "page"}
      readOnly={options.readOnly ?? false}
      onOpenInSessions={options.onOpenInSessions}
      at={options.at}
    />,
  );
  act(() => {
    latest().open();
    latest().receive({
      type: "session",
      session: { ...HEADER, ...options.header },
      rows: options.rows ?? [USER_ROW],
      proposals: options.proposals ?? [],
      open: options.open ?? [],
    });
  });
  return { chat, user: userEvent.setup() };
}

describe("Conversation", () => {
  it("shows the title, profile, model, tokens and cost in the header", () => {
    renderOn();
    const header = screen.getByTestId("conversation-header");
    expect(header).toHaveTextContent("Disk on web-1");
    expect(header).toHaveTextContent("Ops");
    expect(header).toHaveTextContent("gpt-x");
    expect(header).toHaveTextContent("1200 in");
    expect(header).toHaveTextContent("340 out");
    expect(header).toHaveTextContent("$0.0123");
  });

  it("shows Reconnecting while the socket reconnects", () => {
    vi.useFakeTimers();
    try {
      renderOn();
      expect(screen.queryByText("Reconnecting")).not.toBeInTheDocument();
      act(() => latest().drop(1006));
      expect(screen.getByText("Reconnecting")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows Stop during a turn, and End is disabled then", () => {
    renderOn({ header: { turn_in_progress: true } });
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "End" })).toBeDisabled();
  });

  it("ends the session after a confirm", async () => {
    route("POST", "/agent-sessions/s1/end", { ...HEADER, ended_at: "2026-12-13T11:00:00Z", messages: [] });
    const { user } = renderOn();

    await user.click(screen.getByRole("button", { name: "End" }));
    expect(calls("POST", "/agent-sessions/s1/end")).toHaveLength(0);
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "End session" }));

    await waitFor(() => expect(calls("POST", "/agent-sessions/s1/end")).toHaveLength(1));
    expect(await screen.findByText("This agent session has ended")).toBeInTheDocument();
  });

  it("offers Open in Sessions on the page", async () => {
    const onOpenInSessions = vi.fn();
    const { user } = renderOn({ place: "page", onOpenInSessions });
    await user.click(screen.getByRole("button", { name: "Open in Sessions" }));
    expect(onOpenInSessions).toHaveBeenCalled();
    expect(screen.queryByRole("link", { name: "Open in Assistant" })).not.toBeInTheDocument();
  });

  it("offers Open in Assistant in a tab", () => {
    renderOn({ place: "tab" });
    expect(screen.getByRole("link", { name: "Open in Assistant" })).toHaveAttribute("href", "/assistant?session=s1");
    expect(screen.queryByRole("button", { name: "Open in Sessions" })).not.toBeInTheDocument();
  });

  it("draws the timeline in order, with the partial reply after the last row", () => {
    renderOn({ rows: [USER_ROW, AGENT_ROW, LIST_ROW, BLOCKED_ROW, CARD_ROW, NOTE_ROW], open: [proposal()] });
    act(() => latest().receive({ type: "text", text: "Almost" }));

    const transcript = screen.getByRole("log");
    const items = within(transcript).getAllByTestId(/^item-/);
    expect(items.map((item) => item.dataset.testid)).toEqual([
      "item-user",
      "item-agent",
      "item-read",
      "item-blocked",
      "item-card",
      "item-note",
    ]);
    expect(items[0]).toHaveTextContent("Check disk");
    expect(items[1]).toHaveTextContent("Looking at the servers.");
    expect(items[2]).toHaveTextContent("list_servers");
    expect(items[3]).toHaveTextContent("rm_root");
    expect(within(items[4]).getByTestId("approval-card")).toHaveTextContent("df -h");
    expect(items[5]).toHaveTextContent("turn_stopped");
    const partial = screen.getByTestId("partial-reply");
    expect(items[5].compareDocumentPosition(partial) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(partial).toHaveTextContent("Almost");
  });

  it("shows what was given after its message, and each write-up after the last item", () => {
    const running: WriteUp = { ...WRITE_UP, id: "w2", state: "running", finished_at: null, entry_id: null };
    renderOn({
      rows: [USER_ROW, GIVEN_ROW, { ...AGENT_ROW, seq: 3, content: { text: "Done.", tool_calls: [] } }],
      header: { write_ups: [WRITE_UP, running] },
    });

    const parts = within(screen.getByRole("log")).getAllByTestId(/^(item-|write-up)/);
    expect(parts.map((part) => part.dataset.testid)).toEqual([
      "item-user",
      "item-given",
      "item-agent",
      "write-up",
      "write-up",
    ]);
    expect(parts[1]).toHaveTextContent("Given before the start: 1 resolution");
    expect(parts[1]).not.toHaveTextContent("knowledge_given");
    expect(parts[3]).toHaveTextContent("Wrote a resolution: Logs filled the disk");
    expect(parts[4]).toHaveTextContent("Writing down what fixed this…");
  });

  it("lets the person type and send while a write-up runs", async () => {
    const { user } = renderOn();
    act(() =>
      latest().receive({
        type: "rows",
        rows: [],
        turn_in_progress: false,
        totals: { input_tokens: 10, output_tokens: 5, cost_microusd: 100 },
        ended_at: null,
        write_ups: [{ ...WRITE_UP, state: "running", finished_at: null, entry_id: null, entry_title: null }],
      }),
    );

    expect(screen.getByText("Writing down what fixed this…")).toBeInTheDocument();
    const input = screen.getByRole("textbox", { name: "Message" });
    expect(input).toBeEnabled();
    await user.type(input, "One more thing");
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
  });

  describe("at a moment", () => {
    // The person asks at 10:00, the agent answers with its calls at 10:02, and the turn stops at 10:06.
    const ROWS = [
      USER_ROW,
      { ...AGENT_ROW, created_at: "2026-12-13T10:02:00Z" },
      { ...LIST_ROW, created_at: "2026-12-13T10:02:01Z" },
      { ...NOTE_ROW, created_at: "2026-12-13T10:06:00Z" },
    ];

    it("scrolls the first item at or after the moment into view, once", () => {
      const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
      renderOn({ rows: ROWS, at: "2026-12-13T10:01:00Z" });

      const items = within(screen.getByRole("log")).getAllByTestId(/^item-/);
      expect(items.map((item) => item.dataset.rowTime)).toEqual([
        "2026-12-13T10:00:00Z",
        "2026-12-13T10:02:00Z",
        "2026-12-13T10:02:00Z",
        "2026-12-13T10:02:00Z",
        "2026-12-13T10:02:00Z",
        "2026-12-13T10:06:00Z",
      ]);
      expect(scroll.mock.contexts).toEqual([items[1]]);
      expect(scroll).toHaveBeenCalledWith({ block: "center" });

      act(() =>
        latest().receive({
          type: "rows",
          rows: [{ ...USER_ROW, seq: 7, created_at: "2026-12-13T10:07:00Z" }],
          turn_in_progress: true,
          totals: { input_tokens: 10, output_tokens: 5, cost_microusd: 100 },
          ended_at: null,
          write_ups: [],
        }),
      );
      expect(within(screen.getByRole("log")).getAllByTestId(/^item-/)).toHaveLength(7);
      expect(scroll).toHaveBeenCalledTimes(1);
    });

    it("scrolls to the end when nothing is at or after the moment", () => {
      const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
      renderOn({ rows: ROWS, at: "2026-12-13T10:30:00Z" });

      const items = within(screen.getByRole("log")).getAllByTestId(/^item-/);
      expect(scroll.mock.contexts).toEqual([items.at(-1)]);
      expect(scroll).toHaveBeenCalledWith({ block: "end" });
    });

    it("does not scroll without a moment", () => {
      const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
      renderOn({ rows: ROWS });

      expect(scroll).not.toHaveBeenCalled();
    });
  });

  it("wires a card to approve, edit and reject", async () => {
    route("POST", "/proposals/pr1/reject", proposal({ state: "rejected" }));
    route("POST", "/proposals/pr1/approve", proposal({ state: "approved" }));
    const { user } = renderOn({ rows: [USER_ROW], open: [proposal()] });

    await user.click(screen.getByRole("button", { name: "Reject" }));
    await user.type(screen.getByRole("textbox", { name: "Reason" }), "Not now");
    await user.click(screen.getByRole("button", { name: "Reject proposal" }));
    await waitFor(() => expect(calls("POST", "/proposals/pr1/reject")).toEqual([{ reason: "Not now" }]));
    expect(within(screen.getByTestId("approval-card")).getByText("Rejected")).toBeInTheDocument();
  });

  it("shows a decided proposal's summary and reads it in full on demand", async () => {
    const summary: ProposalSummary = {
      id: "pr1",
      tool: "run_command",
      risk_class: "change",
      server_group_id: "g1",
      server_group_name: "Web",
      servers: ["web-1"],
      step_count: 1,
      state: "rejected",
      created_at: "2026-12-13T10:01:00Z",
      approvers: [],
      reader: READER,
      expires_at: null,
      session_person: "Ada",
    };
    route("GET", "/proposals/pr1", proposal({ state: "rejected" }));
    const { user } = renderOn({ rows: [USER_ROW], proposals: [summary] });

    const line = screen.getByTestId("item-card");
    expect(line).toHaveTextContent("run_command");
    expect(line).toHaveTextContent("Rejected");
    await user.click(within(line).getByRole("button", { name: "Show details" }));
    expect(await within(line).findByTestId("approval-card")).toHaveTextContent("df -h");
  });

  it("shows no composer and no card buttons when read-only", () => {
    renderOn({ readOnly: true, open: [proposal()] });
    expect(screen.queryByRole("textbox", { name: "Message" })).not.toBeInTheDocument();
    const card = screen.getByTestId("approval-card");
    expect(within(card).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "End" })).not.toBeInTheDocument();
  });

  it("says so when the socket refuses the session", () => {
    chat = new Chat({ sessionId: "s1" });
    render(<Conversation chat={chat} place="page" readOnly={false} />);
    act(() => {
      latest().open();
      latest().receive({ type: "refused", reason: "not_found" });
    });
    expect(screen.getByText("This agent session does not exist, or you cannot see it.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Message" })).not.toBeInTheDocument();
  });

  it("reads the profiles for a new chat, and the person's scopes once", async () => {
    renderNew();
    expect(await screen.findByRole("combobox", { name: "Agent profile" })).toHaveTextContent("Ops");
    expect(calls("GET", "/agent-sessions/profiles")).toHaveLength(1);
    expect(calls("GET", "/auth/me")).toHaveLength(1);
    expect(calls("GET", "/server-groups")).toHaveLength(1);
    expect(calls("GET", "/servers")).toHaveLength(0);
  });

  it("lets a person who manages secrets store a finding, reading the servers when the dialog opens", async () => {
    route("GET", "/auth/me", {
      ...ME,
      grants: [{ group_id: "g1", group_name: "Web", manage_secrets: true }],
    });
    route("GET", "/server-groups", [{ id: "g1", name: "Web" }]);
    route("POST", "/agent-sessions", SECRET_LIKE, 422);
    const { user } = renderNew();
    await screen.findByRole("combobox", { name: "Agent profile" });

    await user.type(screen.getByRole("textbox", { name: "Message" }), "use ghp_abcdefghijklmnopqrstuvwxyz0123456789");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(await screen.findByRole("button", { name: "Store in vault" }));

    await waitFor(() => expect(calls("GET", "/servers")).toHaveLength(1));
  });

  it("without a scope, offers only to ask an admin", async () => {
    route("POST", "/agent-sessions", SECRET_LIKE, 422);
    const { user } = renderNew();
    await screen.findByRole("combobox", { name: "Agent profile" });
    await waitFor(() => expect(calls("GET", "/server-groups")).toHaveLength(1));

    await user.type(screen.getByRole("textbox", { name: "Message" }), "use ghp_abcdefghijklmnopqrstuvwxyz0123456789");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Ask an admin to store it")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Store in vault" })).not.toBeInTheDocument();
  });

  it("an admin chats, approves an edited command inline and sees the redacted result", async () => {
    route("POST", "/agent-sessions", { ...HEADER, turn_in_progress: true, messages: [USER_ROW] }, 201);
    const edited = proposal({
      steps: [
        step({
          command: "df -h /var",
          servers: [
            {
              ...step().servers[0],
              edited_by: "Ada",
              history: [
                { approval_id: "a0", command: "df -h", edited_by: null, created_at: "2026-12-13T10:01:00Z" },
              ],
            },
          ],
        }),
      ],
    });
    route("POST", "/proposals/pr1/steps/1/command", edited);
    route("POST", "/proposals/pr1/approve", { ...edited, state: "approved", approvers: ["Ada"] });
    const { user } = renderNew();
    await screen.findByRole("combobox", { name: "Agent profile" });

    // 1. Type and send.
    await user.type(screen.getByRole("textbox", { name: "Message" }), "Check disk");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Check disk")).toBeInTheDocument();
    expect(calls("POST", "/agent-sessions")[0]).toEqual(expect.objectContaining({ message: "Check disk" }));

    // 2. The agent asks to run a command.
    const ask: TranscriptRow = { ...AGENT_ROW, content: { text: null, tool_calls: [AGENT_ROW.content.tool_calls[2]] } };
    act(() => {
      latest().open();
      latest().receive({
        type: "rows",
        rows: [ask],
        turn_in_progress: true,
        totals: { input_tokens: 10, output_tokens: 5, cost_microusd: 100 },
        ended_at: null,
        write_ups: [],
      });
    });

    // 3. The proposal arrives, waiting.
    act(() => latest().receive({ type: "proposal", proposal: proposal() }));
    const card = await screen.findByTestId("approval-card");
    expect(card).toHaveTextContent("df -h");

    // 4. Edit and save.
    await user.click(within(card).getByRole("button", { name: "Edit command" }));
    const box = within(card).getByRole("textbox");
    await user.clear(box);
    await user.type(box, "df -h /var");
    await user.click(within(card).getByRole("button", { name: "Save edit" }));
    await waitFor(() => expect(calls("POST", "/proposals/pr1/steps/1/command")).toEqual([{ command: "df -h /var" }]));
    expect(await within(card).findByText(/Edited by Ada/)).toBeInTheDocument();

    // 5. Approve.
    await user.click(within(card).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(calls("POST", "/proposals/pr1/approve")).toHaveLength(1));

    // 6. The command has run.
    const ran = {
      ...edited,
      state: "run" as const,
      steps: [
        {
          ...edited.steps[0],
          servers: [
            {
              ...edited.steps[0].servers[0],
              state: "run",
              approver: "Ada",
              execution: {
                id: "x1",
                exit_status: 0,
                timed_out: false,
                error: null,
                output: "token=[REDACTED:API_TOKEN] /var 40% used",
                truncated: false,
                duration_ms: 120,
              },
            },
          ],
        },
      ],
    };
    act(() => latest().receive({ type: "proposal", proposal: ran }));

    // 7. The redacted output is behind Show output.
    const done = screen.getByTestId("approval-card");
    expect(within(done).queryByText(/REDACTED:API_TOKEN/)).not.toBeInTheDocument();
    await user.click(within(done).getByRole("button", { name: "Show output" }));
    expect(within(done).getByText(/\[REDACTED:API_TOKEN\] \/var 40% used/)).toBeInTheDocument();
  });
});
