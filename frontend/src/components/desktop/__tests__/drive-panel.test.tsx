import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { stubGuacFactory } from "@/__tests__/helpers/stub-guacamole";
import { DrivePanel } from "@/components/desktop/drive-panel";
import { TerminalProvider, useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { ApiError } from "@/lib/api";
import { type DriveEntry, type DriveFolder, listDrive } from "@/lib/desktop/drive";
import { DesktopSession } from "@/lib/desktop/session";
import { FakeXhr } from "@/lib/terminal/__tests__/fake-xhr";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/desktop/drive", async (orig) => ({
  ...(await orig<typeof import("@/lib/desktop/drive")>()),
  listDrive: vi.fn(),
}));

let store: TerminalStore;

function Grab() {
  const current = useTerminalStore();
  useEffect(() => {
    store = current;
  }, [current]);
  return null;
}

function ActivePanel() {
  const { sessions, activeId } = useTerminals();
  const active = sessions.find((s) => s.id === activeId);
  return active?.kind === "desktop" ? <DrivePanel snapshot={active} /> : null;
}

function entry(name: string, change: Partial<DriveEntry> = {}): DriveEntry {
  return { name, kind: "file", size: 120, modified: "2026-12-01T10:00:00Z", ...change };
}

function folder(path: string, entries: DriveEntry[]): DriveFolder {
  const cut = path.lastIndexOf("/");
  const parent = path === "/" ? null : cut <= 0 ? "/" : path.slice(0, cut);
  return { path, parent, entries, max_bytes: 1 << 30 };
}

const ROOT = folder("/", [entry("reports", { kind: "folder", size: null }), entry("setup.msi")]);

/** A connected RDP desktop whose group allows the drive, and its Shared drive panel. */
async function showPanel(): Promise<DesktopSession> {
  render(
    <TerminalProvider createGuacClient={stubGuacFactory().factory}>
      <Grab />
      <ActivePanel />
    </TerminalProvider>,
  );
  let result!: Promise<unknown>;
  act(() => {
    result = store.openDesktop(
      { serverId: "s-1", serverName: "win-1", protocol: "rdp", accountId: "a-1", accountLabel: "ops", reason: null },
      { width: 1280, height: 720, dpi: 96 },
    );
  });
  const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({
      type: "opened",
      session_id: "r-1",
      protocol: "rdp",
      idle_seconds: 900,
      clipboard: false,
      drive: true,
    });
  });
  return store.session(store.snapshot().activeId as string) as DesktopSession;
}

function row(name: string): HTMLElement {
  const cell = screen.getByText(name).closest("tr");
  if (cell === null) throw new Error(`no row for ${name}`);
  return cell;
}

async function chooseFile(file: File): Promise<void> {
  await userEvent.upload(screen.getByLabelText("Files to upload"), file);
}

beforeEach(() => {
  installFakeWebSocket();
  FakeXhr.reset();
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.mocked(listDrive).mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("DrivePanel", () => {
  it("lists the drive's root, with the note on what it is", async () => {
    vi.mocked(listDrive).mockResolvedValue(ROOT);
    const session = await showPanel();
    const touch = vi.spyOn(session, "touch");

    expect(await screen.findByRole("button", { name: "Open reports" })).toBeInTheDocument();
    expect(listDrive).toHaveBeenCalledWith("r-1", "/");
    expect(row("setup.msi")).toHaveTextContent("120 B");
    expect(
      screen.getByText("Inside Windows this is the drive MegooITAdmin. It is emptied when the session ends."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(touch).toHaveBeenCalled());
  });

  it("opens a folder and goes back through the breadcrumbs", async () => {
    vi.mocked(listDrive).mockImplementation(async (_s, path) =>
      path === "/reports" ? folder("/reports", [entry("q4.xlsx")]) : ROOT,
    );
    await showPanel();

    await userEvent.click(await screen.findByRole("button", { name: "Open reports" }));
    expect(await screen.findByText("q4.xlsx")).toBeInTheDocument();
    const crumbs = screen.getByRole("navigation", { name: "Folder" });
    expect(within(crumbs).getByText("reports")).toHaveAttribute("aria-current", "page");

    await userEvent.click(within(crumbs).getByRole("button", { name: "MegooITAdmin" }));
    expect(await screen.findByText("setup.msi")).toBeInTheDocument();
    expect(listDrive).toHaveBeenLastCalledWith("r-1", "/");
  });

  it("uploads a file into the folder with its progress, then lists it", async () => {
    vi.mocked(listDrive).mockResolvedValue(ROOT);
    await showPanel();
    await screen.findByText("setup.msi");

    await chooseFile(new File(["hello"], "notes.txt"));
    const xhr = FakeXhr.made[0];
    expect(xhr.url).toBe("/api/remote-sessions/r-1/drive/content?path=%2Fnotes.txt&replace=false");
    act(() => xhr.progress(2, 5));
    expect(screen.getByRole("progressbar", { name: "notes.txt" })).toHaveAttribute("aria-valuenow", "40");

    vi.mocked(listDrive).mockResolvedValue(folder("/", [...ROOT.entries, entry("notes.txt", { size: 5 })]));
    await act(async () => xhr.respond(200, { path: "/notes.txt", size: 5, sha256: "a".repeat(64) }));
    expect(await screen.findByText("Uploaded.")).toBeInTheDocument();
    expect(await screen.findByText("notes.txt", { selector: "td *, td" })).toBeInTheDocument();
  });

  it("asks before replacing a file of the same name, and replaces it when told to", async () => {
    vi.mocked(listDrive).mockResolvedValue(ROOT);
    await showPanel();
    await screen.findByText("setup.msi");

    await chooseFile(new File(["new"], "setup.msi"));
    await act(async () => FakeXhr.made[0].respond(409, { detail: "exists" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace setup.msi?" });
    expect(screen.queryByText("A file with this name exists already.")).not.toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole("button", { name: "Replace" }));
    expect(FakeXhr.made).toHaveLength(2);
    expect(FakeXhr.made[1].url).toBe("/api/remote-sessions/r-1/drive/content?path=%2Fsetup.msi&replace=true");
  });

  it("uploads nothing when the person keeps the existing file", async () => {
    vi.mocked(listDrive).mockResolvedValue(ROOT);
    await showPanel();
    await screen.findByText("setup.msi");

    await chooseFile(new File(["new"], "setup.msi"));
    await act(async () => FakeXhr.made[0].respond(409, { detail: "exists" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace setup.msi?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(FakeXhr.made).toHaveLength(1);
  });

  it("downloads a file by its link, which counts as activity", async () => {
    vi.mocked(listDrive).mockResolvedValue(ROOT);
    const session = await showPanel();
    await screen.findByText("setup.msi");
    const link = within(row("setup.msi")).getByRole("link", { name: "Download setup.msi" });
    expect(link).toHaveAttribute("href", "/api/remote-sessions/r-1/drive/content?path=%2Fsetup.msi");
    expect(link).toHaveAttribute("download");
    expect(within(row("reports")).queryByRole("link")).not.toBeInTheDocument();

    const touch = vi.spyOn(session, "touch");
    link.addEventListener("click", (e) => e.preventDefault());
    await userEvent.click(link);
    expect(touch).toHaveBeenCalled();
  });

  it("says when the group's policy turned the drive off, with nothing to do", async () => {
    vi.mocked(listDrive).mockRejectedValue(new ApiError(403, "drive_off"));
    await showPanel();
    expect(await screen.findByText("The group's policy does not allow the shared drive.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Upload" })).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
