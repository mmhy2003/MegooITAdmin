import {
  DesktopSession,
  type DesktopInfo,
  type DesktopSize,
  type DesktopSnapshot,
  type GuacClientFactory,
} from "@/lib/desktop/session";
import {
  TerminalSession,
  type SessionSnapshot,
  type StartResult,
  type TerminalFactory,
  type TerminalInfo,
} from "@/lib/terminal/session";
import { createXterm } from "@/lib/terminal/xterm";

/** The most terminals and desktops a browser tab keeps, as the backend's limit of open sessions per person. */
export const MAX_TERMINALS = 10;

export type TabSession = TerminalSession | DesktopSession;
export type TabSnapshot = SessionSnapshot | DesktopSnapshot;
export type TerminalStoreSnapshot = { version: number; sessions: TabSnapshot[]; activeId: string | null };
export type OpenResult = { ok: true; id: string } | { ok: false; detail: string };

export type TerminalStoreOptions = {
  createTerminal?: TerminalFactory;
  createGuacClient?: GuacClientFactory;
  newId?: () => string;
  location?: Pick<Location, "protocol" | "host">;
  now?: () => number;
};

/**
 * The open terminals and desktops of this browser tab, as tabs, kept outside React so they outlive page changes.
 * `snapshot()` is the same object until something changes, as `useSyncExternalStore` needs.
 */
export class TerminalStore {
  readonly #createTerminal: TerminalFactory;
  readonly #createGuacClient: GuacClientFactory | undefined;
  readonly #newId: () => string;
  readonly #location: Pick<Location, "protocol" | "host"> | undefined;
  readonly #now: (() => number) | undefined;
  #sessions: TabSession[] = [];
  #activeId: string | null = null;
  #listeners = new Set<() => void>();
  #snapshot: TerminalStoreSnapshot = { version: 0, sessions: [], activeId: null };

  constructor(options: TerminalStoreOptions = {}) {
    this.#createTerminal = options.createTerminal ?? createXterm;
    this.#createGuacClient = options.createGuacClient;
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
  open(info: TerminalInfo): Promise<OpenResult> {
    return this.#open(() => this.#makeTerminal(info), (session) => session.start());
  }

  /** Open a desktop at `size` as the active tab, as `open` does a terminal. */
  openDesktop(info: DesktopInfo, size: DesktopSize): Promise<OpenResult> {
    return this.#open(() => this.#makeDesktop(info), (session) => session.start(size));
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

  /**
   * Open a new session for a tab's server and account, in the tab's place; a desktop opens at its last size. A refusal
   * stays shown in the tab.
   */
  async reconnect(id: string): Promise<OpenResult> {
    const index = this.#sessions.findIndex((s) => s.id === id);
    if (index < 0) return { ok: false, detail: "not_found" };
    const old = this.#sessions[index];
    let session: TabSession;
    let start: () => Promise<StartResult>;
    if (old instanceof DesktopSession) {
      const desktop = this.#makeDesktop(old.info);
      const size = old.size();
      start = () => desktop.start(size);
      session = desktop;
    } else {
      const terminal = this.#makeTerminal(old.info);
      start = () => terminal.start();
      session = terminal;
    }
    old.dispose();
    this.#sessions = this.#sessions.map((s) => (s === old ? session : s));
    if (this.#activeId === id) this.#activeId = session.id;
    this.#changed();
    const result = await start();
    return result.ok ? { ok: true, id: session.id } : result;
  }

  session(id: string): TabSession | undefined {
    return this.#sessions.find((s) => s.id === id);
  }

  /** The tab's session when it is a terminal. */
  terminal(id: string): TerminalSession | undefined {
    const session = this.session(id);
    return session instanceof TerminalSession ? session : undefined;
  }

  /** The terminals and desktops that are open. */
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

  async #open<S extends TabSession>(make: () => S, start: (session: S) => Promise<StartResult>): Promise<OpenResult> {
    if (this.#sessions.length >= MAX_TERMINALS) return { ok: false, detail: "too_many_sessions" };
    const previous = this.#activeId;
    const session = make();
    this.#sessions = [...this.#sessions, session];
    this.#activeId = session.id;
    this.#changed();
    const result = await start(session);
    if (result.ok) return { ok: true, id: session.id };
    if (this.#sessions.includes(session)) {
      this.#remove(session);
      if (previous !== null && this.session(previous) !== undefined) this.#activeId = previous;
      this.#changed();
    }
    return result;
  }

  #makeTerminal(info: TerminalInfo): TerminalSession {
    return new TerminalSession(this.#newId(), info, {
      createTerminal: this.#createTerminal,
      onChange: () => this.#changed(),
      location: this.#location,
      now: this.#now,
    });
  }

  #makeDesktop(info: DesktopInfo): DesktopSession {
    return new DesktopSession(this.#newId(), info, {
      createGuacClient: this.#createGuacClient,
      onChange: () => this.#changed(),
      location: this.#location,
      now: this.#now,
    });
  }

  #remove(session: TabSession): void {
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
