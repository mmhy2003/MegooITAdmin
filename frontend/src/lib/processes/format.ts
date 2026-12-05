import { formatBytes } from "@/lib/metrics";
import type { ProcessLabel, Protection } from "@/lib/processes/socket";

const DASH = "—";
const STATES: Record<string, string> = {
  R: "Running",
  S: "Sleeping",
  D: "Waiting on disk",
  Z: "Zombie",
  T: "Stopped",
  t: "Traced",
  I: "Idle",
  X: "Dead",
};
const TIME = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const DATE = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });

export const PROTECTION_TEXT: Record<Protection, string> = {
  pid_1: "PID 1 is the system's first process.",
  kernel: "A kernel thread.",
  sshd: "sshd keeps you able to sign in.",
  platform: "Runs as MegooITAdmin's own account, or inside one of its sessions.",
  group: "A protected name of this group.",
};

/** CPU with one decimal, where 100% is one core; a dash before the process's second sample. */
export function formatCpu(cpu: number | null): string {
  return cpu === null ? DASH : `${cpu.toFixed(1)}%`;
}

/** The resident memory and its share of the server's memory; the share is a dash when the total is not known. */
export function formatRss(bytes: number, total: number): { size: string; percent: string } {
  return { size: formatBytes(bytes), percent: total > 0 ? `${((bytes / total) * 100).toFixed(1)}%` : DASH };
}

/** The word for a state letter of /proc; a letter we do not know stays as it is. */
export function stateText(state: string): string {
  return STATES[state] ?? state;
}

/** The time for a process started today, in local time, otherwise the date. */
export function formatStarted(iso: string, now: number = Date.now()): string {
  const started = new Date(iso);
  return started.toDateString() === new Date(now).toDateString() ? TIME.format(started) : DATE.format(started);
}

/** What the "Belongs to" column shows. */
export function labelText(label: ProcessLabel | null): string {
  return label === null ? DASH : label.name;
}
