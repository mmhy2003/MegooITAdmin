import { vi } from "vitest";
import type { TerminalFactory, TerminalLike } from "@/lib/terminal/session";
import type { ViewTerminal } from "@/lib/recording/player";

type Listener<T> = (value: T) => void;

/** A terminal the test drives by hand: it records what it is given and fires its events on demand. */
export class StubTerminal implements TerminalLike {
  cols = 80;
  rows = 24;
  written: (string | Uint8Array)[] = [];
  opened: HTMLElement[] = [];
  disposed = false;
  focused = 0;
  /** Called through the factory's `fit()`; a test may make it call `resizeTo`. */
  fit = vi.fn();
  #data = new Set<Listener<string>>();
  #binary = new Set<Listener<string>>();
  #resize = new Set<Listener<{ cols: number; rows: number }>>();
  #selectionChange = new Set<Listener<void>>();
  #selection = "";

  open(parent: HTMLElement): void {
    this.opened.push(parent);
  }

  write(data: string | Uint8Array): void {
    this.written.push(data);
  }

  focus(): void {
    this.focused += 1;
  }

  dispose(): void {
    this.disposed = true;
  }

  onData(listener: Listener<string>) {
    return subscribe(this.#data, listener);
  }

  onBinary(listener: Listener<string>) {
    return subscribe(this.#binary, listener);
  }

  onResize(listener: Listener<{ cols: number; rows: number }>) {
    return subscribe(this.#resize, listener);
  }

  onSelectionChange(listener: Listener<void>) {
    return subscribe(this.#selectionChange, listener);
  }

  getSelection(): string {
    return this.#selection;
  }

  /** The person selects `text`; an empty text clears the selection. */
  select(text: string): void {
    this.#selection = text;
    for (const listener of this.#selectionChange) listener();
  }

  /** The person types (or pastes) `text`. */
  type(text: string): void {
    for (const listener of this.#data) listener(text);
  }

  /** The terminal takes a new size, as xterm does when fitted. */
  resizeTo(cols: number, rows: number): void {
    this.cols = cols;
    this.rows = rows;
    for (const listener of this.#resize) listener({ cols, rows });
  }

  /** The text written so far, with byte chunks decoded. */
  text(): string {
    const decoder = new TextDecoder();
    return this.written.map((part) => (typeof part === "string" ? part : decoder.decode(part))).join("");
  }
}

function subscribe<T>(set: Set<Listener<T>>, listener: Listener<T>) {
  set.add(listener);
  return { dispose: () => void set.delete(listener) };
}

/** A factory of stub terminals, and every terminal it made, in order. */
export function stubFactory(): { factory: TerminalFactory; terminals: StubTerminal[] } {
  const terminals: StubTerminal[] = [];
  const factory: TerminalFactory = async () => {
    const terminal = new StubTerminal();
    terminals.push(terminal);
    return { terminal, fit: () => terminal.fit(), dispose: () => terminal.dispose() };
  };
  return { factory, terminals };
}

/** A read-only terminal for the player and the watch pane: it records what it is written, its resets and sizes. */
export class StubViewTerminal implements ViewTerminal {
  written: (string | Uint8Array)[] = [];
  resets = 0;
  resizes: [number, number][] = [];
  opened: HTMLElement[] = [];

  open(el: HTMLElement): void {
    this.opened.push(el);
  }

  write(data: string | Uint8Array): void {
    this.written.push(data);
  }

  reset(): void {
    this.resets += 1;
    this.written = [];
  }

  resize(cols: number, rows: number): void {
    this.resizes.push([cols, rows]);
  }

  /** The text written since the last reset, with byte chunks decoded. */
  text(): string {
    const decoder = new TextDecoder();
    return this.written.map((part) => (typeof part === "string" ? part : decoder.decode(part))).join("");
  }
}
