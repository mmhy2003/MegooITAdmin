import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { driveDownloadHref, driveErrorText, listDrive, uploadToDrive } from "@/lib/desktop/drive";
import { FakeXhr } from "@/lib/terminal/__tests__/fake-xhr";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("listDrive", () => {
  it("asks for the folder by path", async () => {
    const folder = { path: "/a b", parent: "/", entries: [], max_bytes: 10 };
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify(folder), { status: 200, headers: { "content-type": "application/json" } }),
    );
    await expect(listDrive("s-1", "/a b")).resolves.toEqual(folder);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/remote-sessions/s-1/drive?path=%2Fa%20b");
  });

  it("rejects with the refusal's detail", async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ detail: "drive_off" }), {
        status: 403,
        headers: { "content-type": "application/json" },
      }),
    );
    await expect(listDrive("s-1", "/")).rejects.toEqual(new ApiError(403, "drive_off", { detail: "drive_off" }));
  });
});

describe("uploadToDrive", () => {
  it("puts the file with credentials, reports progress and resolves with the server's answer", async () => {
    const xhr = new FakeXhr();
    const onProgress = vi.fn();
    const blob = new Blob(["hello"]);
    const upload = uploadToDrive(
      "s-1",
      "/docs/a.txt",
      blob,
      { replace: true, onProgress },
      () => xhr as unknown as XMLHttpRequest,
    );
    expect(xhr.method).toBe("PUT");
    expect(xhr.url).toBe("/api/remote-sessions/s-1/drive/content?path=%2Fdocs%2Fa.txt&replace=true");
    expect(xhr.withCredentials).toBe(true);
    expect(xhr.body).toBe(blob);
    xhr.progress(2, 5);
    expect(onProgress).toHaveBeenCalledWith(2, 5);
    xhr.respond(200, { path: "/docs/a.txt", size: 5, sha256: "ab" });
    await expect(upload.promise).resolves.toEqual({ path: "/docs/a.txt", size: 5, sha256: "ab" });
  });

  it("rejects a refusal with its detail", async () => {
    const xhr = new FakeXhr();
    const upload = uploadToDrive("s-1", "/a.txt", new Blob(["x"]), { replace: false }, () => {
      return xhr as unknown as XMLHttpRequest;
    });
    xhr.respond(409, { detail: "exists" });
    await expect(upload.promise).rejects.toEqual(new ApiError(409, "exists"));
  });
});

describe("driveDownloadHref", () => {
  it("is the content route of the path", () => {
    expect(driveDownloadHref("s-1", "/docs/a b.txt")).toBe(
      "/api/remote-sessions/s-1/drive/content?path=%2Fdocs%2Fa%20b.txt",
    );
  });
});

describe("driveErrorText", () => {
  it("has a text for each refusal of the drive", () => {
    expect(driveErrorText("drive_off")).toBe("The group's policy does not allow the shared drive.");
    expect(driveErrorText("exists")).toBe("A file with this name exists already.");
    expect(driveErrorText("too_large")).toBe("It is larger than the limit of this installation.");
    expect(driveErrorText("too_many_transfers")).toBe("Three transfers are running. Wait for one to finish.");
    expect(driveErrorText("bad_path")).toBe("This path is not allowed.");
    expect(driveErrorText("not_live")).toBe("The desktop ended, and its shared drive with it.");
    expect(driveErrorText("no_such_file")).toBe("It does not exist any more.");
  });
});
