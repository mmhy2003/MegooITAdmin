import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/api";
import type { Container } from "@/lib/checks";
import { cpuBetween, type LiveAnswer, type LiveContainer, liveRows, readLive } from "@/lib/containers/live";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function live(id: string, cpuUsec: number | null, memory: number | null = 1_048_576): LiveContainer {
  return {
    container_id: id,
    name: `name-${id}`,
    image: "nginx:1.27",
    compose_project: "shop",
    compose_service: "web",
    state: "running",
    status: "Up 2 hours",
    cpu_usec: cpuUsec,
    memory_bytes: memory,
  };
}

function answer(clock: number | null, containers: LiveContainer[], status: LiveAnswer["status"] = "ok"): LiveAnswer {
  return { status, read_at: "2026-12-05T14:02:41Z", clock, require_reason: false, containers };
}

function stored(id: string): Container {
  return {
    container_id: id,
    runtime: "docker",
    name: `name-${id}`,
    image: "nginx:1.27",
    compose_project: null,
    compose_service: null,
    state: "exited",
    status: "Exited (0) 3 hours ago",
    first_seen_at: "2026-12-05T10:00:00Z",
    last_seen_at: "2026-12-05T14:00:00Z",
  };
}

describe("cpuBetween", () => {
  it("knows no CPU without an earlier answer", () => {
    const cpu = cpuBetween(null, answer(100, [live("a", 5_000_000), live("b", 1)]));
    expect([...cpu.entries()]).toEqual([
      ["a", null],
      ["b", null],
    ]);
  });

  it("gives the share of one core between two answers, one core being 100, to one decimal", () => {
    const before = answer(100, [live("a", 5_000_000), live("b", 1_000_000)]);
    const after = answer(102, [live("a", 6_000_000), live("b", 1_333_333)]);
    const cpu = cpuBetween(before, after);
    expect(cpu.get("a")).toBe(50);
    expect(cpu.get("b")).toBe(16.7);
  });

  it("gives null when the CPU time went down, as after a restart", () => {
    const cpu = cpuBetween(answer(100, [live("a", 5_000_000)]), answer(102, [live("a", 1_000)]));
    expect(cpu.get("a")).toBeNull();
  });

  it("gives null when a number is missing or the clock did not advance", () => {
    expect(cpuBetween(answer(100, [live("a", null)]), answer(102, [live("a", 1)])).get("a")).toBeNull();
    expect(cpuBetween(answer(100, [live("a", 1)]), answer(102, [live("a", null)])).get("a")).toBeNull();
    expect(cpuBetween(answer(100, []), answer(102, [live("a", 1)])).get("a")).toBeNull();
    expect(cpuBetween(answer(null, [live("a", 1)]), answer(102, [live("a", 2)])).get("a")).toBeNull();
    expect(cpuBetween(answer(102, [live("a", 1)]), answer(102, [live("a", 2)])).get("a")).toBeNull();
  });

  it("gives null after an earlier answer that was not ok", () => {
    const cpu = cpuBetween(answer(100, [live("a", 1)], "timeout"), answer(102, [live("a", 2_000_000)]));
    expect(cpu.get("a")).toBeNull();
  });

  it("gives an empty map for an answer that is not ok", () => {
    expect(cpuBetween(answer(100, [live("a", 1)]), answer(null, [], "failed")).size).toBe(0);
  });
});

describe("liveRows", () => {
  it("shows an ok answer's containers with their CPU and memory", () => {
    const result = liveRows([stored("old")], answer(102, [live("a", 6_000_000, 2_048)]), new Map([["a", 50]]));
    expect(result).toEqual({
      live: true,
      rows: [
        {
          container_id: "a",
          name: "name-a",
          image: "nginx:1.27",
          compose_project: "shop",
          compose_service: "web",
          state: "running",
          status: "Up 2 hours",
          cpu: 50,
          memory_bytes: 2_048,
        },
      ],
    });
  });

  it("gives a container the map does not know a null CPU", () => {
    expect(liveRows([], answer(102, [live("a", 1)]), new Map()).rows[0].cpu).toBeNull();
  });

  it("falls back to the stored rows, without CPU and memory, when there is no answer or it failed", () => {
    const expected = {
      live: false,
      rows: [
        {
          container_id: "old",
          name: "name-old",
          image: "nginx:1.27",
          compose_project: null,
          compose_service: null,
          state: "exited",
          status: "Exited (0) 3 hours ago",
          cpu: null,
          memory_bytes: null,
        },
      ],
    };
    expect(liveRows([stored("old")], null, new Map())).toEqual(expected);
    expect(liveRows([stored("old")], answer(null, [], "unreachable"), new Map())).toEqual(expected);
  });
});

describe("readLive", () => {
  it("reads a server's live containers as a background read", async () => {
    const done = answer(102, [live("a", 1)]);
    vi.mocked(apiFetch).mockResolvedValue(done);
    await expect(readLive("s1")).resolves.toEqual(done);
    expect(apiFetch).toHaveBeenCalledWith("/servers/s1/containers/live", { background: true });
  });
});
