import {
  TerminalSession,
  type SessionSnapshot,
  type TerminalFactory,
  type TerminalInfo,
} from "@/lib/terminal/session";
import { createXterm } from "@/lib/terminal/xterm";

/** The most terminals a browser tab keeps, as the backend's limit of open sessions per person. */
export const MAX_TERMINALS = 10;

export type TerminalStoreSnapshot = { version: number; sessions: SessionSnapshot[]; activeId: string | null };
export type OpenResult = { ok: true; id: string } | { ok: false; detail: string };

export type TerminalStoreOptions = {
  createTerminal?: TerminalFactory;
  newId?: () => string;
  location?: Pick<Location, "protocol" | "host">;
  now?: () => number;
};

/**
 * The open terminals of this browser tab, as tabs, kept outside React so they outlive page changes.
 * `snapshot()` is the same object until something changes, as `useSyncExternalStore` needs.
 */
export class TerminalStore {
  readonly #createTerminal: TerminalFactory;
  readonly #newId: () => string;
  readonly #location: Pick<Location, "protocol" | "host"> | undefined;
  readonly #now: (() => number) | undefined;
  #sessions: TerminalSession[] = [];
  #activeId: string | null = null;
  #listeners = new Set<() => void>();
  #snapshot: TerminalStoreSnapshot = { version: 0, sessions: [], activeId: null };

  constructor(options: TerminalStoreOptions = {}) {
    this.#createTerminal = options.createTerminal ?? createXterm;
    this.#newId = options.newId ?? (() => crypto.randomUUID());
    this.#location = options.location;
    this.#now = options.now;
  }

  subscribe(listener: () => void): () => void {
    this.#listeners.add(listener);
    return () => void this.#listeners.delete(listener);
  }

  snapshot(): TerminalStoreSnapshot {
    return this.#snapshot;
  }

  /** Open a terminal as the active tab. A start that is refused or fails removes the tab again. */
  async open(info: TerminalInfo): Promise<OpenResult> {
    if (this.#sessions.length >= MAX_TERMINALS) return { ok: false, detail: "too_many_sessions" };
    const previous = this.#activeId;
    const session = this.#make(info);
    this.#sessions = [...this.#sessions, session];
    this.#activeId = session.id;
    this.#changed();
    const result = await session.start();
    if (result.ok) return { ok: true, id: session.id };
    if (this.#sessions.includes(session)) {
      this.#remove(session);
      if (previous !== null && this.session(previous) !== undefined) this.#activeId = previous;
      this.#changed();
    }
    return result;
  }

  select(id: string): void {
    if (id === this.#activeId || this.session(id) === undefined) return;
    this.#activeId = id;
    this.#changed();
  }

  /** Close a tab and end its session; the active tab moves to the next one, or the one before. */
  close(id: string): void {
    const session = this.session(id);
    if (session === undefined) return;
    this.#remove(session);
    this.#changed();
  }

  /** Open a new session for a tab's server and account, in the tab's place. A refusal stays shown in the tab. */
  async reconnect(id: string): Promise<OpenResult> {
    const index = this.#sessions.findIndex((s) => s.id === id);
    if (index < 0) return { ok: false, detail: "not_found" };
    const old = this.#sessions[index];
    const session = this.#make(old.info);
    old.dispose();
    this.#sessions = this.#sessions.map((s) => (s === old ? session : s));
    if (this.#activeId === id) this.#activeId = session.id;
    this.#changed();
    const result = await session.start();
    return result.ok ? { ok: true, id: session.id } : result;
  }

  session(id: string): TerminalSession | undefined {
    return this.#sessions.find((s) => s.id === id);
  }

  /** The terminals whose shell is open. */
  connectedCount(): number {
    return this.#sessions.filter((s) => s.snapshot().state === "connected").length;
  }

  /** Final: every session ends and nobody is told. */
  dispose(): void {
    this.#listeners.clear();
    for (const session of this.#sessions) session.dispose();
    this.#sessions = [];
    this.#activeId = null;
  }

  #make(info: TerminalInfo): TerminalSession {
    return new TerminalSession(this.#newId(), info, {
      createTerminal: this.#createTerminal,
      onChange: () => this.#changed(),
      location: this.#location,
      now: this.#now,
    });
  }

  #remove(session: TerminalSession): void {
    const index = this.#sessions.indexOf(session);
    session.dispose();
    this.#sessions = this.#sessions.filter((s) => s !== session);
    if (this.#activeId === session.id) {
      const neighbour = this.#sessions[index] ?? this.#sessions[index - 1];
      this.#activeId = neighbour?.id ?? null;
    }
  }

  #changed(): void {
    this.#snapshot = {
      version: this.#snapshot.version + 1,
      sessions: this.#sessions.map((s) => s.snapshot()),
      activeId: this.#activeId,
    };
    for (const listener of this.#listeners) listener();
  }
}
