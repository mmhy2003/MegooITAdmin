import { apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { PROTECTION_TEXT } from "@/lib/processes/format";
import type { ProcessRow } from "@/lib/processes/socket";

/** What a person may do to one process: a signal, or a new nice value. */
export type Action = "TERM" | "KILL" | "HUP" | "STOP" | "CONT" | "priority";

/** The actions in the order the menus list them. */
export const ACTION_ORDER: readonly Action[] = ["TERM", "KILL", "HUP", "STOP", "CONT", "priority"];

/**
 * How each action is shown: the dialog's title, the button that starts and confirms it, and what it does. A group that
 * asks for a reason asks it before the actions that `needsReason`, the ones that stop a process.
 */
export const ACTIONS: Record<Action, { title: string; button: string; what: string; needsReason: boolean }> = {
  TERM: {
    title: "End this process?",
    button: "End",
    what: "Asks the process to stop (SIGTERM). Most programs tidy up and exit.",
    needsReason: true,
  },
  KILL: {
    title: "Kill this process?",
    button: "Kill",
    what: "Stops the process at once (SIGKILL). It cannot tidy up.",
    needsReason: true,
  },
  HUP: {
    title: "Send HUP to this process?",
    button: "Send HUP",
    what: "Sends SIGHUP. Many services reload their settings; a program that does not handle it ends.",
    needsReason: false,
  },
  STOP: {
    title: "Send STOP to this process?",
    button: "Send STOP",
    what: "Freezes the process (SIGSTOP) until it gets CONT.",
    needsReason: true,
  },
  CONT: {
    title: "Send CONT to this process?",
    button: "Send CONT",
    what: "Lets a stopped process run again (SIGCONT).",
    needsReason: false,
  },
  priority: {
    title: "Change this process's priority?",
    button: "Change priority",
    what: "Sets the nice value: -20 runs first, 19 last.",
    needsReason: false,
  },
};

/**
 * Why no action can be taken on a process, or null when one can: it is protected, megoo-ctl is older than version 2,
 * or it has ended.
 */
export function blockedBy(row: ProcessRow, ctl: number | null, ended: boolean): string | null {
  if (row.protected !== null) return PROTECTION_TEXT[row.protected];
  if (ctl === null || ctl < 2) return refusalText("ctl_out_of_date", row.pid);
  if (ended) return "This process has ended.";
  return null;
}

/** What the backend answers to an action that was carried out. */
export type ActionDone = { name: string; pid: number; at: string };

/** Sends a signal to the process `pid` that started at `start`; a refusal throws `ApiError` (409 with its reason). */
export function sendSignal(
  serverId: string,
  pid: number,
  body: { start: number; signal: Exclude<Action, "priority">; reason: string | null },
): Promise<ActionDone> {
  return apiFetch<ActionDone>(`/servers/${serverId}/processes/${pid}/signal`, { body });
}

/** Sets the nice value of the process `pid` that started at `start`; a refusal throws `ApiError`. */
export function changePriority(
  serverId: string,
  pid: number,
  body: { start: number; priority: number; reason: string | null },
): Promise<ActionDone> {
  return apiFetch<ActionDone>(`/servers/${serverId}/processes/${pid}/priority`, { body });
}

/** The sentence for an action the backend refused. */
export function refusalText(detail: string, pid: number): string {
  switch (detail) {
    case "process_gone":
      return "The process has already ended.";
    case "pid_reused":
      return `PID ${pid} now belongs to another process. Nothing was sent.`;
    case "protected":
      return "This process is protected. Nothing was sent.";
    case "reason_required":
      return "This group asks for a reason.";
    case "ctl_out_of_date":
      return "Run the setup script on this server again to use actions.";
    case "denied":
      return "The server refused the action.";
    default:
      return messageFor(detail);
  }
}

/** HH:MM:SS in local time. */
export function clock(iso: string): string {
  const at = new Date(iso);
  return [at.getHours(), at.getMinutes(), at.getSeconds()].map((n) => String(n).padStart(2, "0")).join(":");
}

/** The line shown above the table once an action was carried out. */
export function doneText(action: Action, name: string, pid: number, at: string, priority?: number): string {
  if (action === "priority") return `Priority ${priority} was set for ${name} (PID ${pid}) at ${clock(at)}.`;
  // End and Kill are named as their buttons are; the other signals by their own names.
  const what = action === "TERM" ? "End" : action === "KILL" ? "Kill" : action;
  return `${what} was sent to ${name} (PID ${pid}) at ${clock(at)}.`;
}
