import { describe, expect, it } from "vitest";
import {
  countdown,
  daysText,
  DEFAULT_POLICY,
  hoursText,
  idleLeft,
  MAX_RECORDING_DAYS,
  MIN_RECORDING_DAYS,
  type SessionHours,
  WARN_BEFORE_IDLE,
} from "@/lib/terminal/policy";

const OFFICE: SessionHours = { days: [1, 2, 3, 4, 5], from: "08:00", to: "18:00", time_zone: "Africa/Cairo" };

describe("DEFAULT_POLICY", () => {
  it("matches the backend's defaults", () => {
    expect(DEFAULT_POLICY).toEqual({
      require_reason: false,
      require_second_factor: false,
      hours: null,
      idle_minutes: 15,
      recording_days: 90,
      file_transfer: false,
      desktop_clipboard: false,
      desktop_drive: false,
    });
    expect(WARN_BEFORE_IDLE).toBe(60);
    expect([MIN_RECORDING_DAYS, MAX_RECORDING_DAYS]).toEqual([1, 3650]);
  });
});

describe("daysText", () => {
  it("joins runs of three days or more with a dash", () => {
    expect(daysText([1, 2, 3, 4, 5])).toBe("Mon–Fri");
    expect(daysText([1, 2, 3, 5, 6, 7])).toBe("Mon–Wed, Fri–Sun");
  });

  it("lists shorter runs one by one", () => {
    expect(daysText([1, 3])).toBe("Mon, Wed");
    expect(daysText([6, 7])).toBe("Sat, Sun");
    expect(daysText([7, 6, 6])).toBe("Sat, Sun");
  });

  it("says every day for all seven", () => {
    expect(daysText([1, 2, 3, 4, 5, 6, 7])).toBe("Every day");
  });
});

describe("hoursText", () => {
  it("gives days, times and the time zone", () => {
    expect(hoursText(OFFICE)).toBe("Mon–Fri, 08:00–18:00 (Africa/Cairo)");
  });

  it("says any time without hours", () => {
    expect(hoursText(null)).toBe("Any time");
  });
});

describe("idleLeft", () => {
  it("counts the seconds left since the last input", () => {
    expect(idleLeft(1_000, 900, 61_000)).toBe(840);
  });

  it("never goes below 0", () => {
    expect(idleLeft(0, 60, 3_600_000)).toBe(0);
  });
});

describe("countdown", () => {
  it("shows minutes and two-digit seconds", () => {
    expect(countdown(245)).toBe("4:05");
    expect(countdown(59)).toBe("0:59");
    expect(countdown(0)).toBe("0:00");
    expect(countdown(59.4)).toBe("1:00");
  });
});
