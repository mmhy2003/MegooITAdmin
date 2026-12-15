import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { saveBlob } from "@/lib/save-blob";

const createObjectURL = vi.fn(() => "blob:http://localhost/1");
const revokeObjectURL = vi.fn();

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL }));
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  createObjectURL.mockClear();
  revokeObjectURL.mockClear();
});

describe("saveBlob", () => {
  it("clicks an anchor to the Blob's URL with the name to download", () => {
    const clicked: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicked.push(this);
    });
    const blob = new Blob(["PK"], { type: "application/zip" });

    saveBlob(blob, "audit-export.zip");

    expect(createObjectURL).toHaveBeenCalledWith(blob);
    expect(clicked).toHaveLength(1);
    expect(clicked[0].href).toBe("blob:http://localhost/1");
    expect(clicked[0].download).toBe("audit-export.zip");
  });

  it("revokes the URL only after 10 seconds, so the download can start", () => {
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    saveBlob(new Blob(["PK"]), "audit-export.zip");

    vi.advanceTimersByTime(9_999);
    expect(revokeObjectURL).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:http://localhost/1");
  });
});
