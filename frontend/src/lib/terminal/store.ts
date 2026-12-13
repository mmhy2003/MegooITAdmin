import { ChatTab, type ChatTabSnapshot, type ChatTabTarget } from "@/lib/assistant/tab";
import {
  DesktopSession,
  type DesktopInfo,
  type DesktopSize,
  type DesktopSnapshot,
  type GuacClientFactory,
} from "@/lib/desktop/session";
import type { ViewState } from "@/lib/logs/sources";
import { LogTab, type LogTabSnapshot } from "@/lib/logs/tab";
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
/** The most log tabs a browser tab keeps; they are counted apart from terminals and desktops. */
export const MAX_LOG_TABS = 5;
/** The most chat tabs a browser tab keeps; they are counted apart from the others, as log tabs are. */
export const MAX_CHAT_TABS = 5;

/** The most tabs shown side by side. */
const MAX_SHOWN = 3;

export type TabSession = TerminalSession | DesktopSession | LogTab | ChatTab;
export type TabSnapshot = SessionSnapshot | DesktopSnapshot | LogTabSnapshot | ChatTabSnapshot;
/**
 * `shownIds` are the tabs shown side by side, in tab-strip order, with one fraction of the width each in `sizes`;
 * `activeId` is the focused one of them, or null when no tab is open.
 */
export type TerminalStoreSnapshot = {
  version: number;
  sessions: TabSnapshot[];
  activeId: string | null;
  shownIds: string[];
  sizes: number[];
};
export type OpenResult = { ok: true; id: string } | { ok: false; detail: string };
/** `beside`: show the new tab beside the ones shown (in the focused pane's place when three are), not alone. */
export type OpenOptions = { beside?: boolean };

type Layout = { shown: string[]; active: string | null; sizes: number[] };

export type TerminalStoreOptions = {
  createTerminal?: TerminalFactory;
  createGuacClient?: GuacClientFactory;
  newId?: () => string;
  location?: Pick<Location, "protocol" | "host">;
  now?: () => number;
};

/**
 * The open terminals, desktops, log streams and chats of this browser tab, as tabs, kept outside React so they outlive page changes.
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
  #shown: string[] = [];
  #sizes: number[] = [];
  #listeners = new Set<() => void>();
  #snapshot: TerminalStoreSnapshot = { version: 0, sessions: [], activeId: null, shownIds: [], sizes: [] };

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

  /**
   * Open a terminal as the focused tab, shown alone or beside the ones shown. A start that is refused or fails removes
   * the tab again and puts back the layout it found.
   */
  open(info: TerminalInfo, options?: OpenOptions): Promise<OpenResult> {
    return this.#open(() => this.#makeTerminal(info), (session) => session.start(), options);
  }

  /** Open a desktop at `size` as the focused tab, as `open` does a terminal. */
  openDesktop(info: DesktopInfo, size: DesktopSize, options?: OpenOptions): Promise<OpenResult> {
    return this.#open(() => this.#makeDesktop(info), (session) => session.start(size), options);
  }

  /**
   * Open a log stream of `view` as the focused tab, placed as `open` places a terminal. It follows its sources from now
   * until it is closed, shown or not.
   */
  openLogs(view: ViewState, options: OpenOptions = {}): OpenResult {
    if (this.#sessions.filter((s) => s instanceof LogTab).length >= MAX_LOG_TABS) {
      return { ok: false, detail: "too_many_log_tabs" };
    }
    const tab = new LogTab(this.#newId(), view, { onChange: () => this.#changed() });
    this.#sessions = [...this.#sessions, tab];
    this.#place(tab.id, options);
    this.#changed();
    return { ok: true, id: tab.id };
  }

  /**
   * Open a chat as the focused tab, placed as `open` places a terminal: on an agent session (`sessionId`), or a new
   * one about a server (`about`). It follows its session until it is closed, shown or not.
   */
  openChat(target: ChatTabTarget, options: OpenOptions = {}): OpenResult {
    if (this.chatTabs().length >= MAX_CHAT_TABS) return { ok: false, detail: "too_many_chat_tabs" };
    const tab = new ChatTab(this.#newId(), target, { onChange: () => this.#changed(), location: this.#location });
    this.#sessions = [...this.#sessions, tab];
    this.#place(tab.id, options);
    this.#changed();
    return { ok: true, id: tab.id };
  }

  /** Show a tab alone, focused. */
  select(id: string): void {
    if (this.session(id) === undefined) return;
    if (this.#activeId === id && this.#shown.length === 1) return;
    this.#show([id], id);
    this.#changed();
  }

  /**
   * Show a tab beside the ones shown, focused, or take it out. False when it is the only one shown, when three are
   * shown already, or when there is no such tab.
   */
  toggleShown(id: string): boolean {
    if (this.session(id) === undefined) return false;
    if (this.#shown.includes(id)) {
      if (this.#shown.length === 1) return false;
      this.#hide(id);
    } else {
      if (this.#shown.length >= MAX_SHOWN) return false;
      this.#show([...this.#shown, id], id);
    }
    this.#changed();
    return true;
  }

  /** Focus a shown pane. */
  focus(id: string): void {
    if (id === this.#activeId || !this.#shown.includes(id)) return;
    this.#activeId = id;
    this.#changed();
  }

  /** Set the shown panes' widths, one positive number each, as fractions of their sum. */
  resize(sizes: number[]): void {
    if (sizes.length !== this.#shown.length || !sizes.every((size) => size > 0)) return;
    const total = sizes.reduce((sum, size) => sum + size, 0);
    this.#sizes = sizes.map((size) => size / total);
    this.#changed();
  }

  /**
   * Close a tab and end its session. A shown pane's width goes to the others, and focus to the pane on its left; when
   * none is left shown, the next tab, or the one before, is shown alone.
   */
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
    if (old instanceof LogTab || old instanceof ChatTab) return { ok: false, detail: "not_found" };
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
    this.#shown = this.#shown.map((s) => (s === id ? session.id : s));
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

  /** The tab's log stream when it is a log tab. */
  logTab(id: string): LogTab | undefined {
    const session = this.session(id);
    return session instanceof LogTab ? session : undefined;
  }

  /** The tab's chat when it is a chat tab. */
  chatTab(id: string): ChatTab | undefined {
    const session = this.session(id);
    return session instanceof ChatTab ? session : undefined;
  }

  /** The open chat tabs, in tab-strip order. */
  chatTabs(): ChatTab[] {
    return this.#sessions.filter((s): s is ChatTab => s instanceof ChatTab);
  }

  /** Give a log tab a new view: its sources are followed, its settings kept. */
  setLogView(id: string, view: ViewState): void {
    this.logTab(id)?.setView(view);
  }

  /** Someone is watching: tell the log socket of every shown log tab, so a hidden one pauses when its time is up. */
  active(): void {
    for (const id of this.#shown) this.logTab(id)?.feed.active();
  }

  /** The terminals and desktops that are open. */
  connectedCount(): number {
    return this.#remotes().filter((s) => s.snapshot().state === "connected").length;
  }

  /** Final: every session ends and nobody is told. */
  dispose(): void {
    this.#listeners.clear();
    for (const session of this.#sessions) session.dispose();
    this.#sessions = [];
    this.#activeId = null;
    this.#shown = [];
    this.#sizes = [];
  }

  /** The terminals and desktops, without log and chat tabs. */
  #remotes(): (TerminalSession | DesktopSession)[] {
    return this.#sessions.filter(
      (s): s is TerminalSession | DesktopSession => !(s instanceof LogTab) && !(s instanceof ChatTab),
    );
  }

  async #open<S extends TerminalSession | DesktopSession>(
    make: () => S,
    start: (session: S) => Promise<StartResult>,
    options: OpenOptions = {},
  ): Promise<OpenResult> {
    if (this.#remotes().length >= MAX_TERMINALS) return { ok: false, detail: "too_many_sessions" };
    const previous: Layout = { shown: this.#shown, active: this.#activeId, sizes: this.#sizes };
    const session = make();
    this.#sessions = [...this.#sessions, session];
    this.#place(session.id, options);
    this.#changed();
    const result = await start(session);
    if (result.ok) return { ok: true, id: session.id };
    if (this.#sessions.includes(session)) {
      this.#remove(session);
      if (previous.shown.length > 0 && previous.shown.every((id) => this.session(id) !== undefined)) {
        this.#shown = previous.shown;
        this.#activeId = previous.active;
        this.#sizes = previous.sizes;
      }
      this.#changed();
    }
    return result;
  }

  /** Show a new tab focused: alone, or beside the shown ones (in the focused pane's place when three are shown). */
  #place(id: string, options: OpenOptions): void {
    if (!options.beside || this.#shown.length === 0) this.#show([id], id);
    else if (this.#shown.length < MAX_SHOWN) this.#show([...this.#shown, id], id);
    else this.#show([...this.#shown.filter((s) => s !== this.#activeId), id], id);
  }

  /** Show `ids` in tab-strip order with equal widths, `active` focused. */
  #show(ids: string[], active: string | null): void {
    const order = (id: string) => this.#sessions.findIndex((s) => s.id === id);
    this.#shown = [...ids].sort((a, b) => order(a) - order(b));
    this.#sizes = this.#shown.map(() => 1 / this.#shown.length);
    this.#activeId = active;
  }

  /** Take a shown tab out, still in the strip; a focused one passes focus to the pane on its left, or the first. */
  #hide(id: string): void {
    const at = this.#shown.indexOf(id);
    const rest = this.#shown.filter((s) => s !== id);
    const active = this.#activeId === id ? (rest[at - 1] ?? rest[0] ?? null) : this.#activeId;
    this.#show(rest, active);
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
    if (this.#shown.includes(session.id)) this.#hide(session.id);
    session.dispose();
    this.#sessions = this.#sessions.filter((s) => s !== session);
    if (this.#shown.length === 0) {
      const neighbour = this.#sessions[index] ?? this.#sessions[index - 1];
      this.#show(neighbour === undefined ? [] : [neighbour.id], neighbour?.id ?? null);
    }
  }

  #changed(): void {
    this.#snapshot = {
      version: this.#snapshot.version + 1,
      sessions: this.#sessions.map((s) => s.snapshot()),
      activeId: this.#activeId,
      shownIds: [...this.#shown],
      sizes: [...this.#sizes],
    };
    for (const listener of this.#listeners) listener();
  }
}
