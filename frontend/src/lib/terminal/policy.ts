/** A group's remote access policy as the backend sends it (`app/remote/policy.py`), and how it reads. */

/** Allowed hours: ISO weekdays (1 = Monday), "HH:MM" times, in an IANA time zone. `from` after `to` is overnight. */
export type SessionHours = { days: number[]; from: string; to: string; time_zone: string };

export type SessionPolicy = {
  require_reason: boolean;
  require_second_factor: boolean;
  hours: SessionHours | null;
  idle_minutes: number;
  recording_days: number;
  file_transfer: boolean;
  desktop_clipboard: boolean;
  desktop_drive: boolean;
};

/** GET /api/servers/{id}/terminal-access. */
export type TerminalAccess = {
  accounts: string[];
  require_reason: boolean;
  require_second_factor: boolean;
  second_factor_fresh_until: string | null;
  hours: SessionHours | null;
  hours_allow_now: boolean;
  local_time: string | null;
  idle_minutes: number;
};

/** GET /api/servers/{id}/desktop-access: the accounts are offered by label, never with a password. */
export type DesktopAccess = {
  protocol: "rdp" | "vnc";
  accounts: { id: string; label: string }[];
  require_reason: boolean;
  require_second_factor: boolean;
  second_factor_fresh_until: string | null;
  hours: SessionHours | null;
  hours_allow_now: boolean;
  local_time: string | null;
  idle_minutes: number;
  clipboard: boolean;
  /** Only an RDP desktop shares a drive. */
  drive: boolean;
};

export const DEFAULT_POLICY: SessionPolicy = {
  require_reason: false,
  require_second_factor: false,
  hours: null,
  idle_minutes: 15,
  recording_days: 90,
  file_transfer: false,
  desktop_clipboard: false,
  desktop_drive: false,
};

/** The days a group may keep its recordings, as the backend checks them. */
export const MIN_RECORDING_DAYS = 1;
export const MAX_RECORDING_DAYS = 3650;

/** The seconds before the idle end at which the terminal warns. */
export const WARN_BEFORE_IDLE = 60;

const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/** "Mon–Fri" for a run of three days or more, "Mon, Wed" otherwise, and "Every day" for all seven. */
export function daysText(days: number[]): string {
  const sorted = [...new Set(days)].sort((a, b) => a - b);
  if (sorted.length === 7) return "Every day";
  const parts: string[] = [];
  let i = 0;
  while (i < sorted.length) {
    let j = i;
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j += 1;
    if (j - i >= 2) parts.push(`${DAY_NAMES[sorted[i] - 1]}–${DAY_NAMES[sorted[j] - 1]}`);
    else for (let k = i; k <= j; k += 1) parts.push(DAY_NAMES[sorted[k] - 1]);
    i = j + 1;
  }
  return parts.join(", ");
}

/** "Mon–Fri, 08:00–18:00 (Africa/Cairo)", or "Any time" without hours. */
export function hoursText(hours: SessionHours | null): string {
  if (hours === null) return "Any time";
  return `${daysText(hours.days)}, ${hours.from}–${hours.to} (${hours.time_zone})`;
}

/** The seconds left before the idle end, from the last input (ms) and the idle timeout (s); never below 0. */
export function idleLeft(lastInputAt: number, idleSeconds: number, now: number): number {
  return Math.max(0, idleSeconds - (now - lastInputAt) / 1000);
}

/** Seconds as "m:ss", rounded up so that "0:00" means the time is up. */
export function countdown(seconds: number): string {
  const whole = Math.max(0, Math.ceil(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}
