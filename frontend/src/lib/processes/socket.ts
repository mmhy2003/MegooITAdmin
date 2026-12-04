/** The systemd unit or container a process belongs to, read from its cgroup. */
export type ProcessLabel = { kind: "container" | "unit"; name: string };
/** Why no action may touch a process. */
export type Protection = "pid_1" | "kernel" | "sshd" | "platform" | "group";
/** One process of the table; `start` is its start time in clock ticks since boot, `rss` in bytes. */
export type ProcessRow = {
  pid: number;
  start: number;
  started_at: string;
  ppid: number;
  name: string;
  user: string;
  state: string;
  threads: number;
  nice: number;
  /** Null in a process's first sample; 100 is one core. */
  cpu: number | null;
  rss: number;
  kernel: boolean;
  cgroup: string;
  label: ProcessLabel | null;
  cmdline: string;
  protected: Protection | null;
};
export type Port = { address: string; port: number };
export type ServerMessage =
  | {
      type: "watching";
      server_id: string;
      time: string;
      ctl: number | null;
      hidden: boolean;
      require_reason: boolean;
      truncated: boolean;
      memory_total: number;
      processes: ProcessRow[];
    }
  | {
      type: "changes";
      time: string;
      changed: (Partial<ProcessRow> & { pid: number; start: number })[];
      gone: { pid: number; start: number }[];
      truncated: boolean;
    }
  | { type: "details"; pid: number; start: number; ports: Port[] | null; files: number | null; read_at: string }
  | { type: "details_failed"; pid: number; start: number; reason: string }
  | { type: "refused" | "stopped"; reason: string }
  | { type: "error"; detail: string };
export type ProcessSocketStatus = "connecting" | "live" | "reconnecting" | "closed";
