import { describe, expect, it } from "vitest";
import {
  formatCpu,
  formatRss,
  formatStarted,
  labelText,
  PROTECTION_TEXT,
  stateText,
} from "@/lib/processes/format";

describe("formatCpu", () => {
  it("shows a dash before the second sample and one decimal after", () => {
    expect(formatCpu(null)).toBe("—");
    expect(formatCpu(12.34)).toBe("12.3%");
    expect(formatCpu(0)).toBe("0.0%");
    expect(formatCpu(250)).toBe("250.0%");
  });
});

describe("formatRss", () => {
  it("gives the size and the share of the server's memory", () => {
    expect(formatRss(1024 * 1024 * 12, 1024 * 1024 * 1000)).toEqual({ size: "12 MiB", percent: "1.2%" });
    expect(formatRss(0, 1024)).toEqual({ size: "0 B", percent: "0.0%" });
  });

  it("shows a dash for the share when the total is not known", () => {
    expect(formatRss(2048, 0)).toEqual({ size: "2.0 KiB", percent: "—" });
  });
});

describe("stateText", () => {
  it("names each state letter", () => {
    expect(stateText("R")).toBe("Running");
    expect(stateText("S")).toBe("Sleeping");
    expect(stateText("D")).toBe("Waiting on disk");
    expect(stateText("Z")).toBe("Zombie");
    expect(stateText("T")).toBe("Stopped");
    expect(stateText("t")).toBe("Traced");
    expect(stateText("I")).toBe("Idle");
    expect(stateText("X")).toBe("Dead");
  });

  it("keeps a letter it does not know", () => {
    expect(stateText("W")).toBe("W");
  });
});

describe("formatStarted", () => {
  const now = new Date(2026, 11, 5, 15, 30).getTime();

  it("shows the time for a process started today", () => {
    const started = new Date(2026, 11, 5, 9, 7);
    const text = formatStarted(started.toISOString(), now);
    expect(text).toBe(new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" }).format(started));
    expect(text).toMatch(/\d{2}.\d{2}/);
  });

  it("shows the date for a process started on another day", () => {
    const started = new Date(2026, 10, 28, 9, 7);
    const text = formatStarted(started.toISOString(), now);
    expect(text).toBe(
      new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" }).format(started),
    );
    expect(text).toContain("2026");
  });
});

describe("labelText", () => {
  it("gives the unit or container name, or a dash", () => {
    expect(labelText({ kind: "unit", name: "nginx.service" })).toBe("nginx.service");
    expect(labelText({ kind: "container", name: "web" })).toBe("web");
    expect(labelText(null)).toBe("—");
  });
});

describe("PROTECTION_TEXT", () => {
  it("says why each protected process is protected", () => {
    expect(PROTECTION_TEXT).toEqual({
      pid_1: "PID 1 is the system's first process.",
      kernel: "A kernel thread.",
      sshd: "sshd keeps you able to sign in.",
      platform: "Runs as MegooITAdmin's own account, or inside one of its sessions.",
      group: "A protected name of this group.",
    });
  });
});
