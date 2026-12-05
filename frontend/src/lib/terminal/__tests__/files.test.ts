import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import {
  checkDownload,
  deleteFile,
  downloadUrl,
  fileErrorText,
  formatBytes,
  joinPath,
  listFolder,
  opensAs,
  parentOf,
  readText,
  renamedPath,
  renameFile,
  saveText,
  startDownload,
  TEXT_MAX,
  uploadFile,
  type FileEntry,
} from "@/lib/terminal/files";
import { FakeXhr } from "@/lib/terminal/__tests__/fake-xhr";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

function answer(body: unknown, status = 200) {
  fetchMock.mockResolvedValue(
    new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }),
  );
}

function call(index = 0): [string, RequestInit] {
  return fetchMock.mock.calls[index] as [string, RequestInit];
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("paths", () => {
  it("joins a folder and a name", () => {
    expect(joinPath("/", "a.txt")).toBe("/a.txt");
    expect(joinPath("/home/ops", "a.txt")).toBe("/home/ops/a.txt");
    expect(joinPath("/home/ops/", "a.txt")).toBe("/home/ops/a.txt");
  });

  it("finds the parent, and none for the root", () => {
    expect(parentOf("/home/ops/a.txt")).toBe("/home/ops");
    expect(parentOf("/home/ops/")).toBe("/home");
    expect(parentOf("/home")).toBe("/");
    expect(parentOf("/")).toBeNull();
  });

  it("renames within the same folder", () => {
    expect(renamedPath("/home/ops/a.txt", "b.txt")).toBe("/home/ops/b.txt");
    expect(renamedPath("/a.txt", "b.txt")).toBe("/b.txt");
  });

  it("refuses a new name that is empty, a dot name or holds a slash", () => {
    for (const name of ["", ".", "..", "x/y", "/b"]) expect(renamedPath("/home/ops/a.txt", name)).toBeNull();
    expect(renamedPath("/", "b")).toBeNull();
  });
});

describe("opensAs", () => {
  const entry = (change: Partial<FileEntry>): FileEntry => ({
    name: "x",
    kind: "file",
    size: 10,
    modified: null,
    mode: 0o644,
    link_target: null,
    target_kind: null,
    broken_name: false,
    ...change,
  });

  it("opens a folder, or a link to one, as a folder", () => {
    expect(opensAs(entry({ kind: "folder", size: null }))).toBe("folder");
    expect(opensAs(entry({ kind: "link", link_target: "/srv", target_kind: "folder" }))).toBe("folder");
  });

  it("opens a file up to TEXT_MAX in the editor, and a larger one as a download", () => {
    expect(opensAs(entry({ size: TEXT_MAX }))).toBe("editor");
    expect(opensAs(entry({ size: TEXT_MAX + 1 }))).toBe("download");
    expect(opensAs(entry({ kind: "link", link_target: "a", target_kind: "file", size: 5 }))).toBe("editor");
    expect(opensAs(entry({ kind: "link", link_target: "a", target_kind: "file", size: TEXT_MAX + 1 }))).toBe(
      "download",
    );
  });

  it("opens nothing else, nor a broken name", () => {
    expect(opensAs(entry({ kind: "other" }))).toBeNull();
    expect(opensAs(entry({ kind: "link", link_target: "gone", target_kind: null }))).toBeNull();
    expect(opensAs(entry({ kind: "link", link_target: "dev", target_kind: "other" }))).toBeNull();
    expect(opensAs(entry({ broken_name: true }))).toBeNull();
    expect(opensAs(entry({ kind: "folder", broken_name: true }))).toBeNull();
  });
});

describe("formatBytes", () => {
  it("writes binary units", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1536)).toBe("1.5 KiB");
    expect(formatBytes(TEXT_MAX)).toBe("1.0 MiB");
  });
});

describe("fileErrorText", () => {
  const TEXTS: Record<string, string> = {
    no_such_file: "It does not exist any more.",
    permission_denied: "This account may not do this here.",
    exists: "A file with this name exists already.",
    not_empty: "Only an empty folder can be deleted.",
    not_a_file: "This is not a file.",
    is_a_directory: "This is a folder.",
    not_a_folder: "This is not a folder.",
    too_large: "It is larger than the limit of this installation.",
    not_text: "This file is not text, so the editor cannot open it. Download it instead.",
    changed_on_server: "The file changed on the server since you opened it.",
    too_many_transfers: "Three transfers are running. Wait for one to finish.",
    hash_failed: "Its hash could not be computed, so nothing was done. Use the terminal for files this large.",
    sftp_unavailable: "This server does not offer SFTP.",
    connection_lost: "The connection to the server was lost.",
    sftp_failure: "The server refused it.",
    file_transfer_off: "File transfer is off for this server's group.",
    not_live: "The session ended, and file access with it.",
    cross_site: "The download was refused because it did not come from this page.",
    bad_path: "This path is not allowed.",
    cancelled: "Cancelled.",
  };

  it.each(Object.entries(TEXTS))("has the text of %s", (detail, text) => {
    expect(fileErrorText(detail)).toBe(text);
  });

  it("falls back to the general messages", () => {
    expect(fileErrorText("forbidden")).toBe(messageFor("forbidden"));
    expect(fileErrorText("something_new")).toBe(messageFor("something_new"));
  });

  it("shares the switch and the end with the general messages", () => {
    expect(messageFor("file_transfer_off")).toBe(TEXTS.file_transfer_off);
    expect(messageFor("not_live")).toBe(TEXTS.not_live);
  });
});

describe("the fetchers", () => {
  it("lists the home folder, or a folder by path", async () => {
    const folder = { path: "/home/ops", parent: "/home", entries: [], truncated: false, max_bytes: 1 };
    answer(folder);
    await expect(listFolder("s-1")).resolves.toEqual(folder);
    expect(call()[0]).toBe("/api/remote-sessions/s-1/files");

    answer(folder);
    await listFolder("s-1", "/srv/a b&c");
    expect(call(1)[0]).toBe("/api/remote-sessions/s-1/files?path=%2Fsrv%2Fa%20b%26c");
  });

  it("checks a download, and builds its address", async () => {
    answer({ path: "/a", name: "a", size: 3 });
    await expect(checkDownload("s-1", "/a b")).resolves.toEqual({ path: "/a", name: "a", size: 3 });
    expect(call()[0]).toBe("/api/remote-sessions/s-1/files/check?path=%2Fa%20b");
    expect(downloadUrl("s-1", "/a b")).toBe("/api/remote-sessions/s-1/files/content?path=%2Fa%20b");
  });

  it("starts a download only after its check passed", async () => {
    const start = vi.fn();
    answer({ path: "/a", name: "a", size: 3 });
    await startDownload("s-1", "/a", start);
    expect(start).toHaveBeenCalledWith("/api/remote-sessions/s-1/files/content?path=%2Fa");

    start.mockReset();
    answer({ detail: "too_large" }, 413);
    await expect(startDownload("s-1", "/big", start)).rejects.toEqual(
      new ApiError(413, "too_large", { detail: "too_large" }),
    );
    answer({ detail: "too_many_transfers" }, 429);
    await expect(startDownload("s-1", "/a", start)).rejects.toEqual(
      new ApiError(429, "too_many_transfers", { detail: "too_many_transfers" }),
    );
    expect(start).not.toHaveBeenCalled();
  });

  it("downloads through a link with download, so a refusal cannot unload the page", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    answer({ path: "/a", name: "a", size: 3 });

    await startDownload("s-1", "/a b");

    expect(click).toHaveBeenCalledTimes(1);
    const clicked = click.mock.contexts[0] as HTMLAnchorElement;
    expect(clicked.getAttribute("href")).toBe("/api/remote-sessions/s-1/files/content?path=%2Fa%20b");
    expect(clicked.hasAttribute("download")).toBe(true);
    expect(clicked.isConnected).toBe(false);
    click.mockRestore();
  });

  it("reads and saves a text file", async () => {
    const text = { path: "/a", content: "hi", size: 2, sha256: "0".repeat(64), modified: null };
    answer(text);
    await expect(readText("s-1", "/a")).resolves.toEqual(text);
    expect(call()[0]).toBe("/api/remote-sessions/s-1/files/text?path=%2Fa");

    answer({ path: "/a", size: 3, sha256: "1".repeat(64), modified: null });
    const save = { path: "/a", content: "hi!", expected_sha256: "0".repeat(64), overwrite: false };
    await saveText("s-1", save);
    expect(call(1)[0]).toBe("/api/remote-sessions/s-1/files/text");
    expect(call(1)[1].method).toBe("PUT");
    expect(JSON.parse(call(1)[1].body as string)).toEqual(save);
  });

  it("renames and deletes", async () => {
    answer({ path: "/a", new_path: "/b" });
    await expect(renameFile("s-1", "/a", "/b")).resolves.toEqual({ path: "/a", new_path: "/b" });
    expect(call()[0]).toBe("/api/remote-sessions/s-1/files/rename");
    expect(JSON.parse(call()[1].body as string)).toEqual({ path: "/a", new_path: "/b" });

    answer({ path: "/a" });
    await deleteFile("s-1", "/a");
    expect(call(1)[0]).toBe("/api/remote-sessions/s-1/files/delete");
    expect(call(1)[1].method).toBe("POST");
    expect(JSON.parse(call(1)[1].body as string)).toEqual({ path: "/a" });
  });
});

describe("uploadFile", () => {
  function start(options: { replace?: boolean; onProgress?: (loaded: number, total: number) => void } = {}) {
    const xhr = new FakeXhr();
    const blob = new Blob(["hello"]);
    const upload = uploadFile(
      "s-1",
      "/home/ops/a b.txt",
      blob,
      { replace: options.replace ?? false, onProgress: options.onProgress },
      () => xhr as unknown as XMLHttpRequest,
    );
    return { xhr, blob, upload };
  }

  it("puts the body with credentials, reports progress and resolves with the server's answer", async () => {
    const onProgress = vi.fn();
    const { xhr, blob, upload } = start({ onProgress });
    expect(xhr.method).toBe("PUT");
    expect(xhr.url).toBe("/api/remote-sessions/s-1/files/content?path=%2Fhome%2Fops%2Fa%20b.txt&replace=false");
    expect(xhr.withCredentials).toBe(true);
    expect(xhr.body).toBe(blob);

    xhr.progress(2, 5);
    xhr.progress(5, 5);
    expect(onProgress.mock.calls).toEqual([
      [2, 5],
      [5, 5],
    ]);

    const done = { path: "/home/ops/a b.txt", size: 5, sha256: "a".repeat(64) };
    xhr.respond(200, done);
    await expect(upload.promise).resolves.toEqual(done);
  });

  it("asks to replace when told to", () => {
    const { xhr } = start({ replace: true });
    expect(xhr.url).toMatch(/&replace=true$/);
  });

  it("rejects with the server's detail", async () => {
    const { xhr, upload } = start();
    xhr.respond(409, { detail: "exists" });
    await expect(upload.promise).rejects.toEqual(new ApiError(409, "exists"));
  });

  it("rejects with invalid when the refusal has no detail", async () => {
    const { xhr, upload } = start();
    xhr.status = 502;
    xhr.responseText = "<html>Bad gateway</html>";
    xhr.onload?.();
    await expect(upload.promise).rejects.toEqual(new ApiError(502, "invalid"));
  });

  it("rejects with unreachable on a network error", async () => {
    const { xhr, upload } = start();
    xhr.onerror?.();
    await expect(upload.promise).rejects.toEqual(new ApiError(0, "unreachable"));
  });

  it("aborts on cancel and rejects with cancelled", async () => {
    const { xhr, upload } = start();
    upload.cancel();
    expect(xhr.aborted).toBe(true);
    await expect(upload.promise).rejects.toEqual(new ApiError(0, "cancelled"));
  });
});
