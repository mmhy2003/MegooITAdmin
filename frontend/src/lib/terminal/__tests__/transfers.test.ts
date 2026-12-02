import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { uploadToDrive } from "@/lib/desktop/drive";
import { FakeXhr } from "@/lib/terminal/__tests__/fake-xhr";
import { MAX_TRANSFERS, Transfers } from "@/lib/terminal/transfers";

function file(name: string, text = "hello"): File {
  return new File([text], name);
}

let sessionId: string | null;
let onActivity: ReturnType<typeof vi.fn<() => void>>;
let transfers: Transfers;

beforeEach(() => {
  FakeXhr.reset();
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  sessionId = "s-1";
  onActivity = vi.fn<() => void>();
  transfers = new Transfers(() => sessionId, onActivity);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Transfers", () => {
  it("starts an upload into the folder as a running item", () => {
    void transfers.upload(file("a.txt"), "/home/ops", false);

    expect(FakeXhr.made).toHaveLength(1);
    expect(FakeXhr.made[0].url).toBe("/api/remote-sessions/s-1/files/content?path=%2Fhome%2Fops%2Fa.txt&replace=false");
    expect(transfers.snapshot()).toEqual([
      {
        id: expect.any(String),
        name: "a.txt",
        path: "/home/ops/a.txt",
        loaded: 0,
        total: 5,
        state: "running",
        detail: null,
      },
    ]);
  });

  it("uploads through the uploader it was given", () => {
    const drive = new Transfers(() => sessionId, onActivity, uploadToDrive);
    void drive.upload(file("a.txt"), "/docs", false);
    expect(FakeXhr.made[0].url).toBe("/api/remote-sessions/s-1/drive/content?path=%2Fdocs%2Fa.txt&replace=false");
  });

  it("asks to replace when told to", () => {
    void transfers.upload(file("a.txt"), "/", true);
    expect(FakeXhr.made[0].url).toBe("/api/remote-sessions/s-1/files/content?path=%2Fa.txt&replace=true");
  });

  it("keeps the same snapshot until a change, and tells its subscribers", () => {
    const listener = vi.fn();
    const unsubscribe = transfers.subscribe(listener);
    const empty = transfers.snapshot();
    expect(transfers.snapshot()).toBe(empty);

    void transfers.upload(file("a.txt"), "/", false);
    expect(listener).toHaveBeenCalledTimes(1);
    const running = transfers.snapshot();
    expect(running).not.toBe(empty);
    expect(transfers.snapshot()).toBe(running);

    unsubscribe();
    FakeXhr.made[0].progress(2, 5);
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("follows the progress, and counts it as activity", () => {
    void transfers.upload(file("a.txt"), "/", false);
    FakeXhr.made[0].progress(3, 5);

    expect(transfers.snapshot()[0]).toMatchObject({ loaded: 3, total: 5, state: "running" });
    expect(onActivity).toHaveBeenCalledTimes(1);
  });

  it("ends done with the server's answer, and counts the end as activity", async () => {
    const result = transfers.upload(file("a.txt"), "/", false);
    FakeXhr.made[0].respond(200, { path: "/a.txt", size: 5, sha256: "a".repeat(64) });

    await expect(result).resolves.toMatchObject({ state: "done", loaded: 5, detail: null });
    expect(transfers.snapshot()[0]).toMatchObject({ state: "done", loaded: 5 });
    expect(onActivity).toHaveBeenCalledTimes(1);
  });

  it("ends failed with the refusal", async () => {
    const result = transfers.upload(file("a.txt"), "/", false);
    FakeXhr.made[0].respond(409, { detail: "exists" });

    await expect(result).resolves.toMatchObject({ state: "failed", detail: "exists" });
    expect(transfers.snapshot()[0]).toMatchObject({ state: "failed", detail: "exists" });
    expect(onActivity).toHaveBeenCalledTimes(1);
  });

  it(`runs ${MAX_TRANSFERS} at once and refuses a fourth without asking the server`, async () => {
    for (const name of ["a", "b", "c"]) void transfers.upload(file(name), "/", false);
    const fourth = await transfers.upload(file("d"), "/", false);

    expect(MAX_TRANSFERS).toBe(3);
    expect(FakeXhr.made).toHaveLength(3);
    expect(fourth).toMatchObject({ name: "d", state: "failed", detail: "too_many_transfers" });
    expect(transfers.snapshot().map((t) => t.state)).toEqual(["running", "running", "running", "failed"]);

    FakeXhr.made[0].respond(200, { path: "/a", size: 5, sha256: "a".repeat(64) });
    await Promise.resolve();
    void transfers.upload(file("e"), "/", false);
    expect(FakeXhr.made).toHaveLength(4);
  });

  it("refuses a file over the limit without asking the server", async () => {
    await expect(transfers.upload(file("big.bin", "123456"), "/", false, 5)).resolves.toMatchObject({
      name: "big.bin",
      state: "failed",
      detail: "too_large",
    });
    expect(FakeXhr.made).toHaveLength(0);

    void transfers.upload(file("ok.bin", "12345"), "/", false, 5);
    expect(FakeXhr.made).toHaveLength(1);
  });

  it("refuses an upload once the terminal has no session", async () => {
    sessionId = null;
    await expect(transfers.upload(file("a.txt"), "/", false)).resolves.toMatchObject({
      state: "failed",
      detail: "not_live",
    });
    expect(FakeXhr.made).toHaveLength(0);
  });

  it("cancels a running upload", async () => {
    const result = transfers.upload(file("a.txt"), "/", false);
    const { id } = transfers.snapshot()[0];
    transfers.cancel(id);

    expect(FakeXhr.made[0].aborted).toBe(true);
    await expect(result).resolves.toMatchObject({ state: "cancelled", detail: "cancelled" });
    expect(transfers.snapshot()[0].state).toBe("cancelled");
  });

  it("dismisses an item that has ended, but not a running one", async () => {
    const result = transfers.upload(file("a.txt"), "/", false);
    const { id } = transfers.snapshot()[0];
    transfers.dismiss(id);
    expect(transfers.snapshot()).toHaveLength(1);

    FakeXhr.made[0].respond(200, { path: "/a.txt", size: 5, sha256: "a".repeat(64) });
    await result;
    transfers.dismiss(id);
    expect(transfers.snapshot()).toEqual([]);
  });
});
