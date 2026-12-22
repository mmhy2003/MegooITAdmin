import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EventPanel } from "@/components/audit/event-panel";
import { formatTime } from "@/components/profile/profile-page";
import { ApiError } from "@/lib/api";
import type { AuditEvent, OutputOut } from "@/lib/audit/api";
import type { Reader } from "@/lib/audit/links";

const api = vi.hoisted(() => ({
  readEvent: vi.fn<(seq: number) => Promise<AuditEvent>>(),
  readOutput: vi.fn<(seq: number) => Promise<OutputOut>>(),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));

const EVENT: AuditEvent = {
  seq: 77,
  time: "2026-12-01T09:00:00Z",
  actor: { type: "agent", id: "as-1", name: "Disk helper", details: { model: "claude-opus-5-5" } },
  on_behalf_of: { id: "u-ada", name: "Ada Admin" },
  action: "execution.finished",
  category: "execution",
  target: { type: "server", id: "srv-web", name: "web-01" },
  context: { agent_session_id: "as-1", tool_call_id: "tc-1", execution_id: "ex-1", server_group_id: "g-prod" },
  source: { ip: "10.0.0.5", user_agent: "Mozilla/5.0", auth_method: "password", mfa: true },
  reason: "Free some disk space.",
  change: { before: { command: "du -sh /var" }, after: { command: "du -sh /var/log" } },
  result: "success",
  result_detail: { exit_status: 0, duration_ms: 1200 },
  risk_class: "change",
  hash: "abcdef0123",
  prev_hash: "0123abcdef",
};

const REMOTE: AuditEvent = {
  ...EVENT,
  seq: 78,
  actor: { type: "human", id: "u-bob", name: "Bob Operator", details: {} },
  on_behalf_of: null,
  action: "remote_session.started",
  category: "remote_session",
  context: { remote_session: "rs-1", server_group_id: "g-prod" },
  change: null,
  reason: null,
  result_detail: null,
};

const OWNER: Reader = { role: "owner", userId: "u-owner" };
const ADA: Reader = { role: null, userId: "u-ada" };
const OTHER: Reader = { role: null, userId: "u-carl" };

function renderPanel(reader: Reader = OWNER, seq = 77) {
  const onClose = vi.fn();
  const onFilter = vi.fn();
  const onChain = vi.fn();
  render(<EventPanel seq={seq} reader={reader} onClose={onClose} onFilter={onFilter} onChain={onChain} />);
  return { onClose, onFilter, onChain };
}

function panel(): HTMLElement {
  return screen.getByRole("dialog");
}

beforeEach(() => {
  api.readEvent.mockReset().mockImplementation((seq) => Promise.resolve(seq === 78 ? REMOTE : EVENT));
  api.readOutput.mockReset().mockResolvedValue({ output: "4.0K\t/var/log\n", truncated: true, exit_status: 0 });
});

describe("EventPanel", () => {
  it("shows every section of the event", async () => {
    renderPanel();
    const dialog = panel();
    expect(await within(dialog).findByText("execution.finished")).toBeInTheDocument();
    expect(api.readEvent).toHaveBeenCalledWith(77);
    expect(dialog).toHaveClass("w-full", "sm:max-w-[34rem]");
    for (const heading of [
      "Summary",
      "Actor",
      "Target",
      "Source",
      "Context",
      "Reason",
      "Change",
      "Result detail",
      "Output",
      "Links",
      "Raw event",
      "Hash",
    ]) {
      expect(within(dialog).getByRole("heading", { name: heading })).toBeInTheDocument();
    }
    expect(within(dialog).getByText(formatTime(EVENT.time))).toBeInTheDocument();
    expect(within(dialog).getByText("Disk helper")).toBeInTheDocument();
    expect(within(dialog).getByText("Ada Admin")).toBeInTheDocument();
    expect(within(dialog).getByText("web-01")).toBeInTheDocument();
    expect(within(dialog).getByText("10.0.0.5")).toBeInTheDocument();
    expect(within(dialog).getByText("Mozilla/5.0")).toBeInTheDocument();
    expect(within(dialog).getByText("password")).toBeInTheDocument();
    expect(within(dialog).getByText("ex-1")).toHaveClass("font-mono");
    expect(within(dialog).getByText("Free some disk space.")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Before")).toHaveTextContent("du -sh /var");
    expect(within(dialog).getByLabelText("After")).toHaveTextContent("du -sh /var/log");
    expect(within(dialog).getByLabelText("Result detail")).toHaveTextContent('"duration_ms": 1200');
    expect(within(dialog).getByLabelText("Raw event")).toHaveTextContent('"prev_hash": "0123abcdef"');
    expect(within(dialog).getByText("abcdef0123")).toBeInTheDocument();
  });

  it("links an Owner to the transcript, the approval and the server", async () => {
    renderPanel(OWNER);
    const dialog = panel();
    const transcript = await within(dialog).findByRole("link", { name: "Transcript" });
    expect(transcript).toHaveAttribute("href", `/assistant?session=as-1&at=${encodeURIComponent(EVENT.time)}`);
    expect(within(dialog).getByRole("link", { name: "Approval" })).toHaveAttribute("href", "/approvals?proposal=tc-1");
    expect(within(dialog).getByRole("link", { name: "Server" })).toHaveAttribute("href", "/servers/srv-web");
    expect(within(dialog).queryByRole("link", { name: "Recording at this moment" })).not.toBeInTheDocument();
  });

  it("links an entry's event to the entry's page", async () => {
    api.readEvent.mockResolvedValue({
      ...EVENT,
      action: "kb.entry_verified",
      category: "knowledge",
      target: { type: "kb_entry", id: "kb-1", name: "Disk cleanup" },
      context: {},
    });
    renderPanel(OWNER);
    const open = await within(panel()).findByRole("link", { name: "Open entry" });
    expect(open).toHaveAttribute("href", "/knowledge-base/kb-1");
  });

  it("offers no entry link for other events", async () => {
    renderPanel(OWNER);
    await within(panel()).findByText("execution.finished");
    expect(within(panel()).queryByRole("link", { name: "Open entry" })).not.toBeInTheDocument();
  });

  it("gives the session's person the transcript", async () => {
    renderPanel(ADA);
    expect(await within(panel()).findByRole("link", { name: "Transcript" })).toBeInTheDocument();
  });

  it("hides the transcript from someone else", async () => {
    renderPanel(OTHER);
    await within(panel()).findByText("execution.finished");
    expect(within(panel()).queryByRole("link", { name: "Transcript" })).not.toBeInTheDocument();
    expect(within(panel()).getByRole("link", { name: "Approval" })).toBeInTheDocument();
  });

  it("links a platform role to the recording at that moment, and nobody else", async () => {
    renderPanel(OWNER, 78);
    const recording = await within(panel()).findByRole("link", { name: "Recording at this moment" });
    expect(recording).toHaveAttribute("href", `/audit/sessions/rs-1?at=${encodeURIComponent(REMOTE.time)}`);
  });

  it("does not link an Operator to a recording", async () => {
    renderPanel({ role: null, userId: "u-bob" }, 78);
    await within(panel()).findByText("remote_session.started");
    expect(within(panel()).queryByRole("link", { name: "Recording at this moment" })).not.toBeInTheDocument();
    expect(within(panel()).queryByRole("heading", { name: "Output" })).not.toBeInTheDocument();
    expect(within(panel()).queryByRole("heading", { name: "Change" })).not.toBeInTheDocument();
  });

  it("loads the output only when asked", async () => {
    const user = userEvent.setup();
    renderPanel();
    const button = await within(panel()).findByRole("button", { name: "Show output" });
    expect(api.readOutput).not.toHaveBeenCalled();
    await user.click(button);
    expect(api.readOutput).toHaveBeenCalledWith(77);
    expect(await within(panel()).findByLabelText("Output")).toHaveTextContent("/var/log");
    expect(within(panel()).getByText(/The output was cut/)).toBeInTheDocument();
    expect(within(panel()).getByText("Exit status 0")).toBeInTheDocument();
  });

  it("narrows the timeline to the session or the person", async () => {
    const user = userEvent.setup();
    const { onFilter } = renderPanel();
    await user.click(await within(panel()).findByRole("button", { name: "Only this session" }));
    expect(onFilter).toHaveBeenLastCalledWith({ session: "as-1" });
    await user.click(within(panel()).getByRole("button", { name: "Only this person" }));
    expect(onFilter).toHaveBeenLastCalledWith({ person: "u-ada" });
  });

  it("shows the chain the event belongs to", async () => {
    const user = userEvent.setup();
    const { onChain } = renderPanel();
    await user.click(await within(panel()).findByRole("button", { name: "Show the chain" }));
    expect(onChain).toHaveBeenCalledWith(77);
  });

  it("turns the chain button off for an event with no chain", async () => {
    api.readEvent.mockResolvedValue({ ...EVENT, seq: 79, action: "auth.signed_in", target: null, context: {} });
    const { onChain } = renderPanel(OWNER, 79);
    const button = await within(panel()).findByRole("button", { name: "Show the chain" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", "This event has no chain");
    expect(onChain).not.toHaveBeenCalled();
  });

  it("says when the event does not exist or may not be seen", async () => {
    api.readEvent.mockRejectedValue(new ApiError(404, "not_found"));
    renderPanel();
    expect(await within(panel()).findByText("This event does not exist or you may not see it")).toBeInTheDocument();
  });

  it("closes", async () => {
    const user = userEvent.setup();
    const { onClose } = renderPanel();
    await within(panel()).findByText("execution.finished");
    await user.click(within(panel()).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });
});
