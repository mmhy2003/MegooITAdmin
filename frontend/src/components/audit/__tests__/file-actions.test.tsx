import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FileActions } from "@/components/audit/file-actions";
import { formatTime } from "@/components/profile/profile-page";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { listFileActions } from "@/lib/remote-sessions";
import { driveErrorText } from "@/lib/desktop/drive";
import { fileErrorText, type FileAction } from "@/lib/terminal/files";

vi.mock("@/lib/auth/navigate");
vi.mock("@/lib/remote-sessions", async (orig) => ({
  ...(await orig<typeof import("@/lib/remote-sessions")>()),
  listFileActions: vi.fn(),
}));

const SHA = "a".repeat(12) + "b".repeat(52);
const OLD = "c".repeat(12) + "d".repeat(52);

const UPLOADED: FileAction = {
  seq: 1,
  time: "2026-11-30T09:01:00Z",
  action: "sftp.uploaded",
  result: "success",
  actor_name: "Ada Admin",
  path: "/home/deploy/app.conf",
  new_path: null,
  kind: "file",
  size: 2048,
  sha256: SHA,
  reason: null,
  via: null,
  bytes_sent: null,
  overwrite: false,
  replaced: null,
  before: null,
  link_target: null,
  direction: null,
};

function action(seq: number, change: Partial<FileAction>): FileAction {
  return { ...UPLOADED, seq, ...change };
}

function rows(): HTMLElement[] {
  return screen.getAllByRole("row").slice(1);
}

function cells(row: HTMLElement): string[] {
  return within(row)
    .getAllByRole("cell")
    .map((cell) => cell.textContent ?? "");
}

beforeEach(() => {
  vi.mocked(listFileActions).mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("FileActions", () => {
  it("lists each kind of action with its time, path, size and hash", async () => {
    vi.mocked(listFileActions).mockResolvedValue({
      items: [
        UPLOADED,
        action(2, { action: "sftp.downloaded" }),
        action(3, { action: "sftp.downloaded", via: "editor" }),
        action(4, { action: "sftp.edited" }),
        action(5, { action: "sftp.renamed", new_path: "/home/deploy/app.conf.old" }),
        action(6, { action: "sftp.deleted" }),
      ],
      truncated: false,
    });

    render(<FileActions sessionId="s-1" />);

    expect(await screen.findByRole("heading", { name: "File actions" })).toBeInTheDocument();
    expect(listFileActions).toHaveBeenCalledWith("s-1", false);
    expect(rows().map((row) => cells(row)[1])).toEqual([
      "Uploaded",
      "Downloaded",
      "Downloaded (editor)",
      "Edited",
      "Renamed",
      "Deleted",
    ]);
    const first = cells(rows()[0]);
    expect(first[0]).toBe(formatTime(UPLOADED.time));
    expect(first[2]).toBe("/home/deploy/app.conf");
    expect(first[3]).toBe("2.0 KiB");
    expect(first[4]).toContain("aaaaaaaaaaaa");
    expect(first[4]).not.toContain("b");
    expect(first[5]).toBe("Success");
    expect(within(rows()[0]).getByTitle(SHA)).toHaveTextContent("aaaaaaaaaaaa");
    expect(cells(rows()[4])[2]).toBe("/home/deploy/app.conf → /home/deploy/app.conf.old");
  });

  it("lists a desktop's drive and clipboard actions under their own title", async () => {
    vi.mocked(listFileActions).mockResolvedValue({
      items: [
        action(1, { action: "drive.uploaded", path: "/report.xlsx", kind: null }),
        action(2, { action: "drive.downloaded", path: "/out/log.txt", kind: null, size: 512 }),
        action(3, {
          action: "remote_session.clipboard",
          path: null,
          kind: null,
          sha256: null,
          size: 42,
          direction: "to_server",
        }),
        action(4, {
          action: "remote_session.clipboard",
          path: null,
          kind: null,
          sha256: null,
          size: 7,
          direction: "to_browser",
        }),
        action(5, {
          action: "drive.uploaded",
          path: "/big.iso",
          kind: null,
          result: "failure",
          sha256: null,
          reason: "too_large",
        }),
      ],
      truncated: false,
    });

    render(<FileActions sessionId="s-1" desktop />);

    expect(await screen.findByRole("heading", { name: "File and clipboard actions" })).toBeInTheDocument();
    expect(rows().map((row) => cells(row)[1])).toEqual([
      "Uploaded to shared drive",
      "Downloaded from shared drive",
      "Clipboard to server",
      "Clipboard to browser",
      "Uploaded to shared drive",
    ]);
    const upload = cells(rows()[0]);
    expect(upload[2]).toBe("/report.xlsx");
    expect(upload[3]).toBe("2.0 KiB");
    expect(upload[4]).toContain("aaaaaaaaaaaa");
    expect(upload[5]).toBe("Success");
    expect(cells(rows()[1])[3]).toBe("512 B");
    const clipboard = cells(rows()[2]);
    expect(clipboard[2]).toBe("");
    expect(clipboard[3]).toBe("42 B");
    expect(clipboard[4]).toBe("");
    const refused = cells(rows()[4]);
    expect(refused[5]).toContain("Failed");
    expect(refused[5]).toContain(driveErrorText("too_large"));
  });

  it("says when a desktop has no file or clipboard actions", async () => {
    vi.mocked(listFileActions).mockResolvedValue({ items: [], truncated: false });

    render(<FileActions sessionId="s-1" desktop />);

    expect(await screen.findByText("No file or clipboard actions in this session.")).toBeInTheDocument();
  });

  it("copies the full hash", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    vi.mocked(listFileActions).mockResolvedValue({ items: [UPLOADED], truncated: false });

    render(<FileActions sessionId="s-1" />);

    fireEvent.click(await screen.findByRole("button", { name: "Copy the SHA-256 of /home/deploy/app.conf" }));
    expect(writeText).toHaveBeenCalledWith(SHA);
  });

  it("shows the replaced file of an upload and the file before an edit", async () => {
    vi.mocked(listFileActions).mockResolvedValue({
      items: [
        action(1, { replaced: { size: 1024, sha256: OLD } }),
        action(2, { action: "sftp.edited", before: { size: 512, sha256: OLD } }),
      ],
      truncated: false,
    });

    render(<FileActions sessionId="s-1" />);

    expect(await screen.findByText("Replaced: 1.0 KiB, cccccccccccc")).toHaveClass("text-muted-foreground");
    expect(screen.getByText("Before: 512 B, cccccccccccc")).toHaveClass("text-muted-foreground");
  });

  it("shows a failure with its reason and the bytes sent", async () => {
    vi.mocked(listFileActions).mockResolvedValue({
      items: [
        action(1, {
          action: "sftp.downloaded",
          result: "failure",
          sha256: null,
          reason: "connection_lost",
          bytes_sent: 1536,
        }),
      ],
      truncated: false,
    });

    render(<FileActions sessionId="s-1" />);

    const result = cells((await screen.findAllByRole("row"))[1])[5];
    expect(result).toContain("Failed");
    expect(result).toContain(fileErrorText("connection_lost"));
    expect(result).toContain("1.5 KiB sent");
    expect(cells(rows()[0])[4]).toBe("");
  });

  it("says when the session has no file actions", async () => {
    vi.mocked(listFileActions).mockResolvedValue({ items: [], truncated: false });

    render(<FileActions sessionId="s-1" />);

    expect(await screen.findByText("No file actions in this session.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("says when only the first 500 are shown", async () => {
    vi.mocked(listFileActions).mockResolvedValue({ items: [UPLOADED], truncated: true });

    render(<FileActions sessionId="s-1" />);

    expect(await screen.findByText("Showing the first 500 file actions.")).toBeInTheDocument();
  });

  it("shows a refusal", async () => {
    vi.mocked(listFileActions).mockRejectedValue(new ApiError(403, "forbidden"));

    render(<FileActions sessionId="s-1" />);

    expect(await screen.findByText(messageFor("forbidden"))).toBeInTheDocument();
  });

  it("reads a live session's file actions again in the background every 15 seconds", async () => {
    vi.useFakeTimers();
    vi.mocked(listFileActions).mockResolvedValue({ items: [], truncated: false });

    render(<FileActions sessionId="s-1" live />);
    await act(async () => {});
    expect(listFileActions).toHaveBeenCalledTimes(1);

    vi.mocked(listFileActions).mockResolvedValue({ items: [UPLOADED], truncated: false });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000);
    });

    expect(listFileActions).toHaveBeenLastCalledWith("s-1", true);
    expect(screen.getByText("/home/deploy/app.conf")).toBeInTheDocument();
  });

  it("does not read an ended session's file actions again", async () => {
    vi.useFakeTimers();
    vi.mocked(listFileActions).mockResolvedValue({ items: [], truncated: false });

    render(<FileActions sessionId="s-1" />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });

    expect(listFileActions).toHaveBeenCalledTimes(1);
  });
});
