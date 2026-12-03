import { LogFeed, type LogFeedOptions } from "@/lib/logs/feed";
import { sourceLabel, type ViewState } from "@/lib/logs/sources";
import type { StoreSnapshot } from "@/lib/logs/store";
import type { Server } from "@/lib/servers";

export type LogTabStatus = "empty" | "connecting" | "live" | "paused" | "ended";
export type LogTabSnapshot = { kind: "logs"; id: string; view: ViewState; status: LogTabStatus };

export const LOG_TABS_FULL_TEXT = "Five log tabs are open already. Close one first.";

/** The state of a log tab's dot, from its feed's store and the number of sources it follows. */
export function statusOf(snapshot: StoreSnapshot, sourceCount: number): LogTabStatus {
  if (sourceCount === 0) return "empty";
  if (snapshot.idle) return "paused";
  const states = snapshot.entries.map((entry) => entry.state.state);
  if (states.some((state) => state === "ended" || state === "denied")) return "ended";
  if (
    states.some((state) => state === "opening" || state === "retrying") ||
    snapshot.entries.length < sourceCount ||
    snapshot.socket !== "live"
  ) {
    return "connecting";
  }
  return "live";
}

/** A log tab's title: its server (or how many) and its source (or how many), and the server of its first source. */
export function logTabTitle(
  view: ViewState,
  servers: Server[],
): { server: string; source: string; serverId: string | null } {
  const { sources } = view;
  if (sources.length === 0) return { server: "", source: "No sources", serverId: null };
  const ids = [...new Set(sources.map((s) => s.server_id))];
  const server =
    ids.length === 1 ? (servers.find((s) => s.id === ids[0])?.name ?? "Unknown server") : `${ids.length} servers`;
  const source = sources.length === 1 ? sourceLabel(sources[0]) : `${sources.length} sources`;
  return { server, source, serverId: sources[0].server_id };
}

/**
 * A log stream as a workspace tab: its view and a feed that follows it from the moment the tab is made until it is
 * disposed, drawn or not. `onChange` is called only when the view or the status changes, never per line.
 */
export class LogTab {
  readonly id: string;
  readonly feed: LogFeed;
  readonly #onChange: () => void;
  readonly #unsubscribe: () => void;
  #view: ViewState;
  #status: LogTabStatus;
  #snapshot: LogTabSnapshot;

  constructor(id: string, view: ViewState, options: { onChange: () => void; feed?: LogFeedOptions }) {
    this.id = id;
    this.#view = view;
    this.#onChange = options.onChange;
    this.feed = new LogFeed({
      ...options.feed,
      onSwapped: (sources) => {
        this.#view = { ...this.#view, sources };
        this.#publish();
      },
    });
    this.#status = statusOf(this.feed.store.snapshot(), view.sources.length);
    this.#snapshot = this.#make();
    this.#unsubscribe = this.feed.store.subscribe(() => {
      if (this.#update()) this.#publish();
    });
    this.feed.connect();
    this.feed.setSources(view.sources);
  }

  /** The same object until the view or the status changes. */
  snapshot(): LogTabSnapshot {
    return this.#snapshot;
  }

  setView(view: ViewState): void {
    this.#view = view;
    this.feed.setSources(view.sources);
    this.#update();
    this.#publish();
  }

  dispose(): void {
    this.#unsubscribe();
    this.feed.dispose();
  }

  /** Recomputes the status; true when it changed. */
  #update(): boolean {
    const status = statusOf(this.feed.store.snapshot(), this.#view.sources.length);
    if (status === this.#status) return false;
    this.#status = status;
    return true;
  }

  #make(): LogTabSnapshot {
    return { kind: "logs", id: this.id, view: this.#view, status: this.#status };
  }

  #publish(): void {
    this.#snapshot = this.#make();
    this.#onChange();
  }
}
