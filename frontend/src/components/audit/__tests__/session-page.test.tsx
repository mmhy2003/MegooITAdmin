import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { useSearchParams } from "next/navigation";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory, type StubGuacClient } from "@/__tests__/helpers/stub-guacamole";
import { SessionPage } from "@/components/audit/session-page";
import { formatTime } from "@/components/profile/profile-page";
import type { PlatformRole } from "@/lib/access";
import { StubSessionRecording } from "@/lib/desktop/__tests__/stub-recording";
import { RECORDING_MARKER } from "@/lib/desktop/protocol";
import { createPlayer, type PlayerFactory, type RecordingModule } from "@/lib/desktop/replay";
import { ApiError, apiFetch } from "@/lib/api";
import { fetchRecording, getSession, listFileActions, type RemoteSession } from "@/lib/remote-sessions";
import { StubViewTerminal } from "@/lib/terminal/__tests__/stub-terminal";
import type { ViewTerminalFactory } from "@/lib/terminal/xterm";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");
vi.mock("@/lib/remote-sessions", async (orig) => ({
  ...(await orig<typeof import("@/lib/remote-sessions")>()),
  getSession: vi.fn(),
  fetchRecording: vi.fn(),
  terminateSession: vi.fn(),
  listFileActions: vi.fn(),
}));

const LIVE: RemoteSession = {
  id: "s-1",
  user_id: "u-ada",
  user_name: "Ada Admin",
  server_id: "srv-db",
  server_name: "db-01",
  protocol: "ssh",
  server_group_id: "g-production",
  group_name: "production",
  account: "deploy",
  reason: "Restart the queue",
  source_ip: "10.0.0.5",
  started_at: "2026-11-30T09:00:00Z",
  ended_at: null,
  end_reason: null,
  exit_status: null,
  ended_by_name: null,
  end_note: null,
  recording_state: "live",
  recording_bytes: null,
  recording_until: null,
};

const ENDED: RemoteSession = {
  ...LIVE,
  ended_at: "2026-11-30T09:42:05Z",
  end_reason: "terminated",
  ended_by_name: "Olive Owner",
  end_note: "Use the runbook instead",
  recording_state: "available",
  recording_bytes: 2048,
  recording_until: "2027-02-28",
};

/** A recording of one prompt, complete. */
const RECORDING = new Uint8Array([
  ...[0x4d, 0x52, 0x43, 0x31],
  ...[0x72, 0, 0, 0, 0, 0, 0, 0, 4, 0, 80, 0, 24],
  ...[0x65, 0, 0, 0x03, 0xe8, 0, 0, 0, 0],
]);

const factory: ViewTerminalFactory = async () => ({ terminal: new StubViewTerminal(), dispose: () => {} });
const playerFactory: PlayerFactory = async (blob) =>
  createPlayer(blob, { SessionRecording: StubSessionRecording } as unknown as RecordingModule);

let guacClients: StubGuacClient[];

function mockMe(platform_role: PlatformRole | null) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/auth/me") {
      return {
        user: { id: "u-me", name: "Me", email: "me@example.com", platform_role },
        password_changed_at: "2026-11-01T00:00:00Z",
        totp_confirmed_at: null,
        recovery_codes_left: 10,
        grants: [],
      };
    }
    throw new Error(`unexpected ${path}`);
  });
}

function renderPage(session: RemoteSession, role: PlatformRole | null = "owner") {
  mockMe(role);
  vi.mocked(getSession).mockResolvedValue(session);
  const stub = stubGuacFactory();
  guacClients = stub.clients;
  return render(
    <SessionPage
      sessionId="s-1"
      createTerminal={factory}
      createPlayer={playerFactory}
      createGuacClient={stub.factory}
    />,
  );
}

function socket(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
}

/** The value next to `term` in the facts. */
function fact(term: string): string | null {
  const dt = within(screen.getByRole("region", { name: "Session" })).getByText(term, { selector: "dt" });
  return dt.nextElementSibling?.textContent ?? null;
}

beforeEach(() => {
  installFakeWebSocket();
  vi.mocked(apiFetch).mockReset();
  vi.mocked(getSession).mockReset();
  vi.mocked(fetchRecording).mockReset();
  vi.mocked(fetchRecording).mockResolvedValue(RECORDING);
  vi.mocked(listFileActions).mockReset();
  vi.mocked(listFileActions).mockResolvedValue({ items: [], truncated: false });
  StubSessionRecording.instances = [];
  vi.mocked(useSearchParams).mockReturnValue(new URLSearchParams() as unknown as ReturnType<typeof useSearchParams>);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SessionPage", () => {
  it("shows the facts of an ended session, and who ended it with the note", async () => {
    renderPage(ENDED);

    expect(await screen.findByRole("heading", { name: "Ada Admin on db-01" })).toBeInTheDocument();
    expect(getSession).toHaveBeenCalledWith("s-1");
    expect(fact("Person")).toBe("Ada Admin");
    expect(fact("Server")).toBe("db-01");
    expect(fact("Group")).toBe("production");
    expect(fact("Account")).toBe("deploy");
    expect(fact("Reason")).toBe("Restart the queue");
    expect(fact("Source IP")).toBe("10.0.0.5");
    expect(fact("Started")).toBe(formatTime(ENDED.started_at));
    expect(fact("Ended")).toBe(formatTime(ENDED.ended_at!));
    expect(fact("End reason")).toBe("Ended by an Owner");
    expect(screen.getByText("Ended by Olive Owner")).toBeInTheDocument();
    expect(screen.getByText("Note: Use the runbook instead")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to sessions" })).toHaveAttribute("href", "/audit?view=sessions");
  });

  it.each([
    ["ssh", "SSH"],
    ["rdp", "RDP"],
    ["vnc", "VNC"],
  ] as const)("shows the type of a %s session", async (protocol, label) => {
    renderPage({ ...ENDED, protocol });

    await screen.findByRole("heading", { name: "Ada Admin on db-01" });
    expect(fact("Type")).toBe(label);
  });

  it("replays a terminal in the terminal player", async () => {
    renderPage(ENDED);

    expect(await screen.findByRole("button", { name: "Play" })).toBeInTheDocument();
    expect(screen.getByTestId("terminal")).toBeInTheDocument();
    expect(screen.queryByTestId("desktop-replay")).not.toBeInTheDocument();
    expect(StubSessionRecording.instances).toEqual([]);
    expect(await screen.findByRole("heading", { name: "File actions" })).toBeInTheDocument();
  });

  it.each(["rdp", "vnc"] as const)("replays a %s desktop in the desktop player", async (protocol) => {
    vi.mocked(fetchRecording).mockResolvedValue(new TextEncoder().encode(`4.sync,1.0;${RECORDING_MARKER}`));
    renderPage({ ...ENDED, protocol });

    expect(await screen.findByRole("button", { name: "Play" })).toBeInTheDocument();
    expect(screen.getByTestId("desktop-replay")).toContainElement(StubSessionRecording.instances[0].display.element);
    expect(screen.queryByTestId("terminal")).not.toBeInTheDocument();
    expect(fetchRecording).toHaveBeenCalledWith("s-1", expect.any(Function));
    expect(await screen.findByRole("heading", { name: "File and clipboard actions" })).toBeInTheDocument();
  });

  // ENDED lasts 42:05 from 09:00:00; the stub's recording, 50 minutes, is longer, so only the page clamps.
  it.each([
    ["30 seconds in", "2026-11-30T09:00:30Z", 30_000],
    ["before the start", "2026-11-30T08:59:00Z", 0],
    ["after the end", "2026-11-30T10:00:00Z", 2_525_000],
  ])("starts the replay at ?at=, %s", async (_case, at, ms) => {
    vi.mocked(useSearchParams).mockReturnValue(
      new URLSearchParams({ at }) as unknown as ReturnType<typeof useSearchParams>,
    );
    vi.mocked(fetchRecording).mockResolvedValue(new TextEncoder().encode(`4.sync,1.0;${RECORDING_MARKER}`));
    renderPage({ ...ENDED, protocol: "rdp" });
    await screen.findByRole("button", { name: "Play" });

    act(() => {
      StubSessionRecording.instances[0].progress(3_000_000);
      StubSessionRecording.instances[0].load();
    });

    expect(StubSessionRecording.instances[0].position).toBe(ms);
  });

  it("starts the replay at the beginning without ?at=", async () => {
    vi.mocked(fetchRecording).mockResolvedValue(new TextEncoder().encode(`4.sync,1.0;${RECORDING_MARKER}`));
    renderPage({ ...ENDED, protocol: "rdp" });
    await screen.findByRole("button", { name: "Play" });
    const seek = vi.spyOn(StubSessionRecording.instances[0], "seek");

    act(() => {
      StubSessionRecording.instances[0].progress(3_000_000);
      StubSessionRecording.instances[0].load();
    });

    expect(seek).not.toHaveBeenCalled();
  });

  it("says what is missing from a session's facts", async () => {
    renderPage({ ...LIVE, group_name: null, reason: null, source_ip: null });

    await screen.findByRole("heading", { name: "Ada Admin on db-01" });
    expect(fact("Group")).toBe("Deleted");
    expect(fact("Reason")).toBe("None given");
    expect(fact("Source IP")).toBe("Unknown");
    expect(fact("Ended")).toBe("Live");
    expect(fact("End reason")).toBe("");
    expect(screen.queryByText(/^Ended by /)).not.toBeInTheDocument();
  });

  it("lets an Owner watch a live session and end it", async () => {
    renderPage(LIVE, "owner");

    expect(await screen.findByText("Connecting…")).toBeInTheDocument();
    const ws = socket();
    act(() => ws.open());
    expect(ws.sent).toEqual([{ type: "watch", session_id: "s-1" }]);
    expect(fetchRecording).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "End session" }));

    expect(await screen.findByRole("dialog", { name: "End this session?" })).toBeInTheDocument();
  });

  it("reads the session again when the watched session ends, and replays it", async () => {
    renderPage(LIVE, "owner");
    await screen.findByText("Connecting…");
    const ws = socket();
    vi.mocked(getSession).mockResolvedValue(ENDED);

    act(() => {
      ws.open();
      ws.receive({ type: "watching", cols: 80, rows: 24 });
      ws.receive({ type: "ended", reason: "terminated" });
    });

    expect(await screen.findByRole("button", { name: "Play" })).toBeInTheDocument();
    expect(getSession).toHaveBeenCalledTimes(2);
    expect(fetchRecording).toHaveBeenCalledWith("s-1", expect.any(Function));
    expect(screen.queryByRole("button", { name: "End session" })).not.toBeInTheDocument();
  });

  it.each(["rdp", "vnc"] as const)("lets an Owner watch a live %s desktop and end it", async (protocol) => {
    renderPage({ ...LIVE, protocol }, "owner");

    expect(await screen.findByText("Connecting…")).toBeInTheDocument();
    const ws = socket();
    expect(ws.url).toMatch(/\/api\/ws\/desktop\/watch$/);
    act(() => {
      ws.open();
      ws.receive({ type: "watching", protocol });
    });
    expect(ws.sent).toEqual([{ type: "watch", session_id: "s-1" }]);
    expect(await screen.findByText("Watching read-only")).toBeInTheDocument();
    await vi.waitFor(() => expect(guacClients).toHaveLength(1));
    expect(screen.getByTestId("desktop-watch")).toContainElement(guacClients[0].display.element);
    expect(screen.queryByTestId("terminal")).not.toBeInTheDocument();
    expect(fetchRecording).not.toHaveBeenCalled();

    const end = screen.getAllByRole("button", { name: "End session" });
    expect(end).toHaveLength(1);
    fireEvent.click(end[0]);

    expect(await screen.findByRole("dialog", { name: "End this session?" })).toBeInTheDocument();
  });

  it("reads the desktop again when the watched desktop ends", async () => {
    renderPage({ ...LIVE, protocol: "rdp" }, "owner");
    await screen.findByText("Connecting…");
    const ws = socket();
    vi.mocked(getSession).mockResolvedValue({ ...ENDED, protocol: "rdp", recording_state: "not_recorded" });

    act(() => {
      ws.open();
      ws.receive({ type: "watching", protocol: "rdp" });
      ws.receive({ type: "ended", reason: "terminated" });
    });

    expect(await screen.findByText("This session was not recorded.")).toBeInTheDocument();
    expect(getSession).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("button", { name: "End session" })).not.toBeInTheDocument();
  });

  it("shows an Auditor nothing of a live desktop but that it replays after it ends", async () => {
    renderPage({ ...LIVE, protocol: "rdp" }, "auditor");

    expect(await screen.findByText("You can replay this session after it ends.")).toBeInTheDocument();
    expect(FakeWebSocket.instances).toEqual([]);
    expect(screen.queryByTestId("desktop-watch")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "End session" })).not.toBeInTheDocument();
  });

  it("tells an Auditor to replay a live session after it ends", async () => {
    renderPage(LIVE, "auditor");

    expect(await screen.findByText("You can replay this session after it ends.")).toBeInTheDocument();
    expect(FakeWebSocket.instances).toEqual([]);
    expect(screen.queryByRole("button", { name: "End session" })).not.toBeInTheDocument();
  });

  it.each<PlatformRole>(["owner", "auditor"])("replays an available recording for the %s", async (role) => {
    renderPage(ENDED, role);

    expect(await screen.findByRole("button", { name: "Play" })).toBeInTheDocument();
    expect(fetchRecording).toHaveBeenCalledWith("s-1", expect.any(Function));
    expect(FakeWebSocket.instances).toEqual([]);
  });

  it.each<PlatformRole>(["owner", "auditor"])("lists the file actions of a session for the %s", async (role) => {
    renderPage(LIVE, role);

    expect(await screen.findByRole("heading", { name: "File actions" })).toBeInTheDocument();
    expect(await screen.findByText("No file actions in this session.")).toBeInTheDocument();
    expect(listFileActions).toHaveBeenCalledWith("s-1", false);
  });

  it("says a recording was deleted after the retention", async () => {
    renderPage({ ...ENDED, recording_state: "deleted" });

    expect(await screen.findByText("This recording was deleted after the group's retention.")).toBeInTheDocument();
    expect(fetchRecording).not.toHaveBeenCalled();
  });

  it("says a session was not recorded", async () => {
    renderPage({ ...ENDED, recording_state: "not_recorded" });

    expect(await screen.findByText("This session was not recorded.")).toBeInTheDocument();
    expect(fetchRecording).not.toHaveBeenCalled();
  });

  it("says a session that does not exist does not exist", async () => {
    mockMe("owner");
    vi.mocked(getSession).mockRejectedValue(new ApiError(404, "not_found"));
    render(<SessionPage sessionId="s-1" createTerminal={factory} />);

    expect(await screen.findByText("This session does not exist.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to sessions" })).toHaveAttribute("href", "/audit?view=sessions");
  });

  it("gives an Admin the placeholder and does not read the session", async () => {
    renderPage(ENDED, null);

    expect(await screen.findByText("Not built yet")).toBeInTheDocument();
    expect(getSession).not.toHaveBeenCalled();
  });
});
