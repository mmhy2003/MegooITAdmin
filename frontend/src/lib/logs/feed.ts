import { apiFetch } from "@/lib/api";
import type { Container } from "@/lib/checks";
import { LogSocket } from "@/lib/logs/socket";
import { encodeSource, swapContainers, wire, type LogSource } from "@/lib/logs/sources";
import { LogStore } from "@/lib/logs/store";

export type LogFeedOptions = {
  /** Told when sources were changed by a container swap, before they are subscribed to. */
  onSwapped?: (sources: LogSource[]) => void;
  /** Passed to the store: how it waits for the next frame. */
  frame?: (cb: () => void) => void;
  /** Passed to the store and the socket. */
  now?: () => number;
};

/** The key of a list of sources: the same for the same sources in the same order. */
function keyOf(sources: LogSource[]): string {
  return sources.map(encodeSource).join(" ");
}

/**
 * One log socket and one store following a list of sources, outside React, so a log keeps following while nothing
 * draws it. A container gone from its server's list is swapped for the one with its name, said through `onSwapped`
 * before the sources are subscribed to.
 */
export class LogFeed {
  readonly store: LogStore;
  readonly #onSwapped?: (sources: LogSource[]) => void;
  readonly #now?: () => number;
  #socket: LogSocket | null = null;
  #sources: LogSource[] = [];
  #key = "";
  /** Bumped by every new apply and every disconnect: a container list read for an older one is dropped. */
  #generation = 0;
  /** Each server's last list of containers; null when the read failed. */
  readonly #listings = new Map<string, Promise<Container[] | null>>();

  constructor(options: LogFeedOptions = {}) {
    this.#onSwapped = options.onSwapped;
    this.#now = options.now;
    this.store = new LogStore({
      onWanted: (sources) => this.#socket?.subscribe(sources.map(wire)),
      frame: options.frame,
      now: options.now,
    });
  }

  /** Opens a socket, unless one is open, and follows the remembered sources again. */
  connect(): void {
    if (this.#socket !== null) return;
    const store = this.store;
    const socket = new LogSocket({
      onMessage: (m) => store.handle(m),
      onStatus: (s) => store.socketStatus(s),
      onOpen: () => store.socketOpened(),
      now: this.#now,
    });
    this.#socket = socket;
    socket.subscribe(store.wanted().map(wire));
    this.#apply(this.#sources);
  }

  /** Closes the socket and drops every source with its retry timers; the sources are remembered for connect(). */
  disconnect(): void {
    this.#generation += 1;
    this.#socket?.close();
    this.#socket = null;
    this.store.setSources([]);
  }

  /** Final: closes the socket and stops the store. */
  dispose(): void {
    this.disconnect();
    this.store.dispose();
  }

  /** Follow these sources; the same sources again (a new array of them) change nothing. */
  setSources(sources: LogSource[]): void {
    const key = keyOf(sources);
    if (key === this.#key) return;
    this.#sources = sources;
    this.#key = key;
    if (this.#socket !== null) this.#apply(sources);
  }

  /** The sources followed, after any container swap. */
  sources(): LogSource[] {
    return this.#sources;
  }

  /**
   * A container may have been recreated since its list was read: Reconnect reads it again, and a container gone from
   * it is swapped for the one with its name. A failed read, or any other source, reconnects as it was.
   */
  reconnect(id: string): void {
    const source = this.#sources.find((s) => encodeSource(s) === id);
    if (source?.kind !== "container" || source.name === null) {
      this.store.reconnect(id);
      return;
    }
    const listing = apiFetch<Container[]>(`/servers/${source.server_id}/containers`).catch(() => null);
    this.#listings.set(source.server_id, listing);
    void listing.then((list) => {
      const swapped = list === null ? null : swapContainers([source], new Map([[source.server_id, list]]));
      if (swapped?.changed && this.#sources.some((s) => encodeSource(s) === id)) {
        this.#remember(this.#sources.map((s) => (encodeSource(s) === id ? swapped.sources[0] : s)));
        this.#onSwapped?.(this.#sources);
        this.store.setSources(this.#sources);
      } else {
        this.store.reconnect(id);
      }
    });
  }

  /** Tells the worker someone is watching (at most once a minute, while open). */
  active(): void {
    this.#socket?.active();
  }

  #remember(sources: LogSource[]): void {
    this.#sources = sources;
    this.#key = keyOf(sources);
  }

  #apply(sources: LogSource[]): void {
    const generation = ++this.#generation;
    const wanted = new Map<string, string[]>();
    for (const s of sources) {
      if (s.kind === "container") wanted.set(s.server_id, [...(wanted.get(s.server_id) ?? []), s.container_id]);
    }
    if (wanted.size === 0) {
      this.store.setSources(sources);
      return;
    }
    // A list read earlier is used while it holds every container asked for. A failed read, or one without an ID
    // asked for now, is read again: an old list could swap a container created since back to the one it replaced.
    const containersOf = async (id: string, ids: string[]) => {
      let list = await this.#listings.get(id);
      if (!list || ids.some((c) => !list!.some((listed) => listed.container_id === c))) {
        const listing = apiFetch<Container[]>(`/servers/${id}/containers`).catch(() => null);
        this.#listings.set(id, listing);
        list = await listing;
      }
      return [id, list] as const;
    };
    // Every source waits for the lists, journals and files too: one subscribe then carries the sources in their
    // order, with any swapped container, and the reads take a moment.
    void Promise.all([...wanted].map(([id, ids]) => containersOf(id, ids))).then((pairs) => {
      if (generation !== this.#generation) return;
      const known = new Map<string, Container[]>();
      for (const [id, list] of pairs) if (list !== null) known.set(id, list);
      const swapped = swapContainers(sources, known);
      if (swapped.changed) {
        this.#remember(swapped.sources);
        this.#onSwapped?.(swapped.sources);
      }
      this.store.setSources(swapped.sources);
    });
  }
}
