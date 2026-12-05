import type { Port, ProcessRow, ProcessSocketStatus, ServerMessage } from "@/lib/processes/socket";
import { keyOf } from "@/lib/processes/view";

export type DetailsState =
  | { state: "loading" }
  | { state: "ok"; ports: Port[] | null; files: number | null; readAt: string }
  | { state: "failed"; reason: string };
export type ProcessSnapshot = {
  version: number;
  socket: ProcessSocketStatus;
  rows: ProcessRow[];
  time: string | null;
  ctl: number | null;
  hidden: boolean;
  requireReason: boolean;
  truncated: boolean;
  memoryTotal: number;
  paused: boolean;
  stopped: string | null;
  refused: string | null;
  /** The last row of the selected process, or of one whose details were asked for, once it ended; by `pid:start`. */
  ended: Record<string, ProcessRow>;
  /** By `pid:start`. */
  details: Record<string, DetailsState>;
};
export type ProcessStoreOptions = { frame?: (cb: () => void) => void };

type Fields = Omit<ProcessSnapshot, "version" | "rows" | "paused">;

/**
 * One server's process table, kept outside React. Takes the socket's messages and tells its listeners at most once per
 * frame; `snapshot()` is the same object until then, as `useSyncExternalStore` needs. While paused, the snapshot keeps
 * its rows and the messages still apply underneath.
 */
export class ProcessStore {
  readonly #frame: (cb: () => void) => void;
  #rows = new Map<string, ProcessRow>();
  #fields: Fields = {
    socket: "connecting",
    time: null,
    ctl: null,
    hidden: false,
    requireReason: false,
    truncated: false,
    memoryTotal: 0,
    stopped: null,
    refused: null,
    ended: {},
    details: {},
  };
  #selected: string | null = null;
  #paused = false;
  #listeners = new Set<() => void>();
  #pending = false;
  #disposed = false;
  #snapshot: ProcessSnapshot;

  constructor(options: ProcessStoreOptions = {}) {
    this.#frame = options.frame ?? ((cb) => requestAnimationFrame(cb));
    this.#snapshot = { version: 0, rows: [], paused: false, ...this.#fields };
  }

  handle(message: ServerMessage): void {
    switch (message.type) {
      case "watching":
        this.#rows = new Map(message.processes.map((row) => [keyOf(row), row]));
        this.#set({
          time: message.time,
          ctl: message.ctl,
          hidden: message.hidden,
          requireReason: message.require_reason,
          truncated: message.truncated,
          memoryTotal: message.memory_total,
          stopped: null,
          refused: null,
        });
        break;
      case "changes":
        this.#changes(message);
        break;
      case "details":
        this.#setDetails(keyOf(message), {
          state: "ok",
          ports: message.ports,
          files: message.files,
          readAt: message.read_at,
        });
        break;
      case "details_failed":
        this.#setDetails(keyOf(message), { state: "failed", reason: message.reason });
        break;
      case "stopped":
        this.#set({ stopped: message.reason });
        break;
      case "refused":
        this.#set({ refused: message.reason });
        break;
      case "error":
        break;
    }
  }

  socketStatus(socket: ProcessSocketStatus): void {
    this.#set({ socket });
  }

  /** The snapshot keeps its rows until resume. */
  pause(): void {
    this.#paused = true;
    this.#schedule();
  }

  /** The snapshot shows the latest rows again. */
  resume(): void {
    this.#paused = false;
    this.#schedule();
  }

  /**
   * The process the details panel shows, by `pid:start`: its last row is kept in `ended` when it goes, details asked
   * or not. The details and ended rows of any other process are dropped, so they do not pile up over a long watch.
   */
  select(key: string | null): void {
    this.#selected = key;
    const keep = <T>(all: Record<string, T>) => (key !== null && key in all ? { [key]: all[key] } : {});
    this.#set({ details: keep(this.#fields.details), ended: keep(this.#fields.ended) });
  }

  askDetails(pid: number, start: number): void {
    this.#setDetails(keyOf({ pid, start }), { state: "loading" });
  }

  subscribe(listener: () => void): () => void {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }

  snapshot(): ProcessSnapshot {
    return this.#snapshot;
  }

  /** Stops notifying: a frame already asked for does nothing. */
  dispose(): void {
    this.#disposed = true;
    this.#listeners.clear();
  }

  #changes(message: Extract<ServerMessage, { type: "changes" }>): void {
    for (const change of message.changed) {
      const key = keyOf(change);
      const known = this.#rows.get(key);
      if (known !== undefined) this.#rows.set(key, { ...known, ...change });
      else if ("name" in change) this.#rows.set(key, change as ProcessRow);
    }
    let ended: Record<string, ProcessRow> | null = null;
    for (const gone of message.gone) {
      const key = keyOf(gone);
      const last = this.#rows.get(key);
      if (last === undefined) continue;
      this.#rows.delete(key);
      if (key === this.#selected || key in this.#fields.details) ended = { ...(ended ?? this.#fields.ended), [key]: last };
    }
    this.#set({ time: message.time, truncated: message.truncated, ...(ended === null ? {} : { ended }) });
  }

  #setDetails(key: string, state: DetailsState): void {
    this.#set({ details: { ...this.#fields.details, [key]: state } });
  }

  #set(fields: Partial<Fields>): void {
    this.#fields = { ...this.#fields, ...fields };
    this.#schedule();
  }

  #schedule(): void {
    if (this.#pending || this.#disposed) return;
    this.#pending = true;
    this.#frame(() => this.#flush());
  }

  #flush(): void {
    this.#pending = false;
    if (this.#disposed) return;
    this.#snapshot = {
      ...this.#fields,
      version: this.#snapshot.version + 1,
      rows: this.#paused ? this.#snapshot.rows : [...this.#rows.values()],
      paused: this.#paused,
    };
    for (const listener of this.#listeners) listener();
  }
}
