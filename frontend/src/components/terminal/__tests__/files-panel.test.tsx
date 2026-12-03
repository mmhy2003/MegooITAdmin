import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket, installFakeWebSocket } from "@/__tests__/helpers/fake-websocket";
import { FilesPanel } from "@/components/terminal/files-panel";
import { TerminalProvider, useTerminals, useTerminalStore } from "@/components/terminal/terminal-provider";
import { ApiError } from "@/lib/api";
import { stubFactory } from "@/lib/terminal/__tests__/stub-terminal";
import {
  type FileEntry,
  type Folder,
  listFolder,
  readText,
  startDownload,
  type Upload,
  type Uploaded,
  uploadFile,
} from "@/lib/terminal/files";
import type { TerminalStore } from "@/lib/terminal/store";

vi.mock("@/lib/terminal/files", async (orig) => ({
  ...(await orig<typeof import("@/lib/terminal/files")>()),
  listFolder: vi.fn(),
  readText: vi.fn(),
  startDownload: vi.fn(),
  uploadFile: vi.fn(),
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
  return active?.kind === "terminal" ? <FilesPanel snapshot={active} /> : null;
}

function entry(name: string, change: Partial<FileEntry> = {}): FileEntry {
  return {
    name,
    kind: "file",
    size: 10,
    modified: "2026-11-30T10:00:00Z",
    mode: 0o644,
    link_target: null,
    target_kind: null,
    broken_name: false,
    ...change,
  };
}

function folder(path: string, entries: FileEntry[], change: Partial<Folder> = {}): Folder {
  const cut = path.lastIndexOf("/");
  const parent = path === "/" ? null : cut <= 0 ? "/" : path.slice(0, cut);
  return { path, parent, entries, truncated: false, max_bytes: 1 << 30, ...change };
}

const HOME = folder("/home/ops", [
  entry("logs", { kind: "folder", size: 4096, mode: 0o755 }),
  entry("app.conf", { size: 120 }),
  entry("big.tar", { size: 5_000_000 }),
  entry("current", { kind: "link", link_target: "/srv/app", target_kind: "folder" }),
  entry("fifo", { kind: "other", size: 0 }),
]);

function Tree({ show }: { show: boolean }) {
  return (
    <TerminalProvider createTerminal={stubFactory().factory}>
      <Grab />
      {show && <ActivePanel />}
    </TerminalProvider>
  );
}

/** Open a terminal with file transfer on, and show its Files panel; `endFirst` ends the session before. */
async function showPanel({ endFirst = false } = {}): Promise<FakeWebSocket> {
  const { rerender } = render(<Tree show={!endFirst} />);
  let result!: Promise<unknown>;
  act(() => {
    result = store.open({ serverId: "id-web-1", serverName: "web-1", account: "ops", reason: null });
  });
  const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  await act(async () => {
    ws.open();
    ws.receive({ type: "accepted" });
    await result;
    ws.receive({ type: "opened", session_id: "r-1", idle_seconds: 900, file_transfer: true });
  });
  if (endFirst) {
    act(() => ws.receive({ type: "ended", reason: "exit", exit_status: 0, duration_seconds: 7 }));
    rerender(<Tree show />);
  }
  return ws;
}

function row(name: string): HTMLElement {
  const cell = screen.getByRole("button", { name: `Open ${name}` }).closest("tr");
  if (cell === null) throw new Error(`no row for ${name}`);
  return cell;
}

type FakeUpload = { file: Blob; path: string; replace: boolean; finish(): void; progress(n: number): void };

/** Uploads that the test ends by hand. */
function fakeUploads(): FakeUpload[] {
  const made: FakeUpload[] = [];
  vi.mocked(uploadFile).mockImplementation((_session, path, file, options): Upload => {
    let resolve!: (u: Uploaded) => void;
    let reject!: (e: unknown) => void;
    const promise = new Promise<Uploaded>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    made.push({
      file,
      path,
      replace: options.replace,
      finish: () => resolve({ path, size: file.size, sha256: "a".repeat(64) }),
      progress: (n) => options.onProgress?.(n, file.size),
    });
    return { promise, cancel: () => reject(new ApiError(0, "cancelled")) };
  });
  return made;
}

beforeEach(() => {
  installFakeWebSocket();
  vi.mocked(listFolder).mockReset();
  vi.mocked(readText).mockReset();
  vi.mocked(startDownload).mockReset();
  vi.mocked(uploadFile).mockReset();
  vi.mocked(readText).mockReturnValue(new Promise(() => {}));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("FilesPanel", () => {
  it("lists the home folder first, with each entry's size, mode and link target", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    await showPanel();

    expect(await screen.findByRole("button", { name: "Open app.conf" })).toBeInTheDocument();
    expect(listFolder).toHaveBeenCalledWith("r-1", undefined);
    expect(screen.getByRole("textbox", { name: "Path" })).toHaveValue("/home/ops");
    expect(row("app.conf")).toHaveTextContent("120 B");
    expect(row("app.conf")).toHaveTextContent("0644");
    expect(row("current")).toHaveTextContent("→ /srv/app");
    expect(within(row("app.conf")).getByRole("button", { name: "Download app.conf" })).toBeInTheDocument();
    expect(within(row("app.conf")).getByRole("button", { name: "Rename app.conf" })).toBeInTheDocument();
    expect(within(row("app.conf")).getByRole("button", { name: "Delete app.conf" })).toBeInTheDocument();
  });

  it("offers no action on a device or a name that is not UTF-8", async () => {
    vi.mocked(listFolder).mockResolvedValue(
      folder("/home/ops", [entry("fifo", { kind: "other" }), entry("b�d", { broken_name: true })]),
    );
    await showPanel();

    const fifo = (await screen.findByText("fifo")).closest("tr") as HTMLElement;
    expect(within(fifo).queryByRole("button")).not.toBeInTheDocument();
    expect(fifo).toHaveTextContent("No actions");
    const broken = screen.getByText("b�d").closest("tr") as HTMLElement;
    expect(within(broken).queryByRole("button")).not.toBeInTheDocument();
    expect(broken).toHaveTextContent("No actions");
  });

  it("opens a folder, goes Up to its parent, and goes to a typed path", async () => {
    vi.mocked(listFolder).mockImplementation(async (_s, path) =>
      path === "/home/ops/logs"
        ? folder("/home/ops/logs", [entry("app.log")])
        : path === "/etc"
          ? folder("/etc", [])
          : HOME,
    );
    await showPanel();

    await userEvent.click(await screen.findByRole("button", { name: "Open logs" }));
    expect(await screen.findByRole("button", { name: "Open app.log" })).toBeInTheDocument();
    expect(listFolder).toHaveBeenLastCalledWith("r-1", "/home/ops/logs");

    await userEvent.click(screen.getByRole("button", { name: "Up" }));
    expect(await screen.findByRole("button", { name: "Open app.conf" })).toBeInTheDocument();
    expect(listFolder).toHaveBeenLastCalledWith("r-1", "/home/ops");

    const field = screen.getByRole("textbox", { name: "Path" });
    await userEvent.clear(field);
    await userEvent.type(field, "/etc{Enter}");
    expect(await screen.findByText("This folder is empty.")).toBeInTheDocument();
    expect(listFolder).toHaveBeenLastCalledWith("r-1", "/etc");
  });

  it("follows a link to a folder", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    await showPanel();

    await userEvent.click(await screen.findByRole("button", { name: "Open current" }));
    expect(listFolder).toHaveBeenLastCalledWith("r-1", "/home/ops/current");
  });

  it("opens a small file in the editor", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    await showPanel();

    await userEvent.click(await screen.findByRole("button", { name: "Open app.conf" }));
    expect(await screen.findByRole("dialog", { name: "Edit app.conf" })).toBeInTheDocument();
    expect(readText).toHaveBeenCalledWith("r-1", "/home/ops/app.conf");
  });

  it("downloads a large file, and the terminal's idle clock moves", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    vi.mocked(startDownload).mockResolvedValue();
    await showPanel();
    const touch = vi.spyOn(store.terminal(store.snapshot().activeId as string)!, "touch");

    await userEvent.click(await screen.findByRole("button", { name: "Open big.tar" }));
    await waitFor(() => expect(startDownload).toHaveBeenCalledWith("r-1", "/home/ops/big.tar"));
    await waitFor(() => expect(touch).toHaveBeenCalled());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows why a download was refused", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    vi.mocked(startDownload).mockRejectedValue(new ApiError(403, "permission_denied"));
    await showPanel();

    await userEvent.click(await screen.findByRole("button", { name: "Download app.conf" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This account may not do this here.");
  });

  it("opens the rename and the delete dialogs of a row", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    await showPanel();

    await userEvent.click(await screen.findByRole("button", { name: "Rename app.conf" }));
    expect(screen.getByRole("dialog", { name: "Rename app.conf" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    await userEvent.click(screen.getByRole("button", { name: "Delete app.conf" }));
    expect(screen.getByRole("dialog", { name: "Delete app.conf?" })).toBeInTheDocument();
  });

  it("uploads dropped files to the shown folder, asks before replacing one, and refreshes after", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    const uploads = fakeUploads();
    await showPanel();
    await screen.findByRole("button", { name: "Open app.conf" });

    const fresh = new File(["new"], "new.txt");
    const same = new File(["conf"], "app.conf");
    fireEvent.drop(screen.getByRole("table"), { dataTransfer: { files: [fresh, same], types: ["Files"] } });

    expect(uploads.map((u) => [u.path, u.replace])).toEqual([["/home/ops/new.txt", false]]);
    const ask = await screen.findByRole("dialog", { name: "Replace app.conf?" });
    await userEvent.click(within(ask).getByRole("button", { name: "Replace" }));
    expect(uploads.map((u) => [u.path, u.replace])).toEqual([
      ["/home/ops/new.txt", false],
      ["/home/ops/app.conf", true],
    ]);

    const before = vi.mocked(listFolder).mock.calls.length;
    await act(async () => uploads[0].finish());
    await waitFor(() => expect(vi.mocked(listFolder).mock.calls.length).toBe(before + 1));
    expect(listFolder).toHaveBeenLastCalledWith("r-1", "/home/ops");
  });

  it("uploads nothing when the person does not replace a file", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    const uploads = fakeUploads();
    await showPanel();
    await screen.findByRole("button", { name: "Open app.conf" });

    const same = new File(["x"], "app.conf");
    fireEvent.drop(screen.getByRole("table"), { dataTransfer: { files: [same], types: ["Files"] } });
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Cancel" }));

    expect(uploads).toHaveLength(0);
  });

  it("uploads the files chosen with Upload", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    const uploads = fakeUploads();
    await showPanel();
    await screen.findByRole("button", { name: "Open app.conf" });

    const files = [new File(["a"], "a.txt"), new File(["b"], "b.txt")];
    await userEvent.upload(screen.getByLabelText("Files to upload"), files);
    expect(uploads.map((u) => u.path)).toEqual(["/home/ops/a.txt", "/home/ops/b.txt"]);
  });

  it("lists the transfers with their progress, and cancels one", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    const uploads = fakeUploads();
    await showPanel();
    await screen.findByRole("button", { name: "Open app.conf" });

    await userEvent.upload(screen.getByLabelText("Files to upload"), new File(["0123456789"], "ten.bin"));
    act(() => uploads[0].progress(4));
    expect(screen.getByRole("progressbar", { name: "ten.bin" })).toHaveAttribute("aria-valuenow", "40");

    await userEvent.click(screen.getByRole("button", { name: "Cancel ten.bin" }));
    const list = screen.getByRole("list", { name: "Transfers" });
    expect(await within(list).findByText("Cancelled.")).toBeInTheDocument();
    expect(within(list).queryByRole("button", { name: "Cancel ten.bin" })).not.toBeInTheDocument();

    await userEvent.click(within(list).getByRole("button", { name: "Dismiss ten.bin" }));
    expect(screen.queryByRole("list", { name: "Transfers" })).not.toBeInTheDocument();
  });

  it("says when only the first entries are shown", async () => {
    vi.mocked(listFolder).mockResolvedValue(folder("/var/spool", [entry("a")], { truncated: true }));
    await showPanel();

    expect(await screen.findByText("Showing the first 5,000 entries.")).toBeInTheDocument();
  });

  it("shows a skeleton while the folder loads", async () => {
    vi.mocked(listFolder).mockReturnValue(new Promise(() => {}));
    await showPanel();

    expect(screen.getByRole("status", { name: "Loading files" })).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it.each([
    ["file_transfer_off", 403, "File transfer is off for this server's group."],
    ["not_live", 409, "The session ended, and file access with it."],
    ["sftp_unavailable", 502, "This server does not offer SFTP."],
  ])("replaces the table with the text of %s and offers no action", async (detail, status, text) => {
    vi.mocked(listFolder).mockRejectedValue(new ApiError(status, detail));
    await showPanel();

    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Upload" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Files to upload")).not.toBeInTheDocument();
  });

  it("shows another refusal of a listing in an alert", async () => {
    vi.mocked(listFolder).mockRejectedValue(new ApiError(404, "no_such_file"));
    await showPanel();

    expect(await screen.findByRole("alert")).toHaveTextContent("It does not exist any more.");
  });

  it("says file access ended with the session", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    const ws = await showPanel();
    await screen.findByRole("button", { name: "Open app.conf" });

    act(() => ws.receive({ type: "ended", reason: "exit", exit_status: 0, duration_seconds: 7 }));
    expect(screen.getByText("The session ended, and file access with it.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("does not move away from the folder shown when an upload ends in another one", async () => {
    vi.mocked(listFolder).mockImplementation(async (_s, path) =>
      path === "/home/ops/logs" ? folder("/home/ops/logs", [entry("app.log")]) : HOME,
    );
    const uploads = fakeUploads();
    await showPanel();
    await screen.findByRole("button", { name: "Open app.conf" });

    await userEvent.upload(screen.getByLabelText("Files to upload"), new File(["a"], "a.txt"));
    await userEvent.click(screen.getByRole("button", { name: "Open logs" }));
    await screen.findByRole("button", { name: "Open app.log" });
    const before = vi.mocked(listFolder).mock.calls.length;

    await act(async () => uploads[0].finish());
    expect(vi.mocked(listFolder).mock.calls.length).toBe(before);
    expect(screen.getByRole("button", { name: "Open app.log" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Path" })).toHaveValue("/home/ops/logs");
  });

  it("asks nothing of the server for a session that has ended", async () => {
    vi.mocked(listFolder).mockResolvedValue(HOME);
    await showPanel({ endFirst: true });

    expect(screen.getByText("The session ended, and file access with it.")).toBeInTheDocument();
    expect(listFolder).not.toHaveBeenCalled();
  });

  it("puts the shown folder back in the path field when a typed path is refused", async () => {
    vi.mocked(listFolder).mockImplementation(async (_s, path) => {
      if (path === "/nope") throw new ApiError(404, "no_such_file");
      return HOME;
    });
    await showPanel();
    await screen.findByRole("button", { name: "Open app.conf" });

    const field = screen.getByRole("textbox", { name: "Path" });
    await userEvent.clear(field);
    await userEvent.type(field, "/nope{Enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent("It does not exist any more.");
    expect(field).toHaveValue("/home/ops");
  });
});
