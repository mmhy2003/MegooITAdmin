import type { ITheme } from "@xterm/xterm";
import type { TerminalFactory } from "@/lib/terminal/session";

/** The theme's tokens on the page's root, which follow the light/dark switch. */
function readTheme(root: HTMLElement): ITheme {
  const style = getComputedStyle(root);
  const token = (name: string) => style.getPropertyValue(`--${name}`).trim();
  const [bg, fg, cyan, pink, green, amber, violet, surface] = [
    "bg",
    "fg",
    "cyan",
    "pink",
    "green",
    "amber",
    "violet",
    "surface-2",
  ].map(token);
  return {
    background: bg,
    foreground: fg,
    cursor: cyan,
    cursorAccent: bg,
    black: surface,
    red: pink,
    green,
    yellow: amber,
    blue: cyan,
    magenta: violet,
    cyan,
    white: fg,
    brightBlack: surface,
    brightRed: pink,
    brightGreen: green,
    brightYellow: amber,
    brightBlue: cyan,
    brightMagenta: violet,
    brightCyan: cyan,
    brightWhite: fg,
  };
}

/** Geist Mono, from the variable `next/font` sets in `app/layout.tsx`, with the system's monospace after it. */
function fontFamily(root: HTMLElement): string {
  const geistMono = getComputedStyle(root).getPropertyValue("--font-geist-mono").trim();
  return [geistMono, "ui-monospace", "monospace"].filter(Boolean).join(", ");
}

/** An xterm with its fit addon, loaded only when the first terminal opens, in the theme's colours. */
export const createXterm: TerminalFactory = async () => {
  const [{ Terminal }, { FitAddon }] = await Promise.all([
    import("@xterm/xterm"),
    import("@xterm/addon-fit"),
    import("@xterm/xterm/css/xterm.css"),
  ]);
  const root = document.documentElement;
  const terminal = new Terminal({
    cursorBlink: true,
    fontFamily: fontFamily(root),
    fontSize: 14,
    scrollback: 5000,
    theme: readTheme(root),
  });
  const fitAddon = new FitAddon();
  terminal.loadAddon(fitAddon);
  const observer = new MutationObserver(() => {
    terminal.options.theme = readTheme(root);
  });
  observer.observe(root, { attributes: true, attributeFilter: ["data-theme"] });
  return {
    terminal,
    fit: () => fitAddon.fit(),
    dispose: () => {
      observer.disconnect();
      terminal.dispose();
    },
  };
};
