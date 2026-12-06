import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/api";
import { readUnitLines, readUnits, type UnitLinesAnswer, type UnitsAnswer } from "@/lib/units/listing";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

describe("readUnits", () => {
  it("reads a server's units as a background read", async () => {
    const answer: UnitsAnswer = {
      status: "ok",
      read_at: "2026-12-05T14:02:41Z",
      truncated: false,
      require_reason: true,
      units: [],
    };
    vi.mocked(apiFetch).mockResolvedValue(answer);
    await expect(readUnits("s1")).resolves.toEqual(answer);
    expect(apiFetch).toHaveBeenCalledWith("/servers/s1/units", { background: true });
  });
});

describe("readUnitLines", () => {
  it("reads a unit's last log lines, its name encoded, as a person's read", async () => {
    const answer: UnitLinesAnswer = { status: "ok", read_at: "2026-12-05T14:02:41Z", lines: [] };
    vi.mocked(apiFetch).mockResolvedValue(answer);
    await expect(readUnitLines("s1", "getty@tty1.service")).resolves.toEqual(answer);
    expect(apiFetch).toHaveBeenCalledWith("/servers/s1/units/getty%40tty1.service/log-lines");
  });
});
