"use client";

import * as React from "react";
import type { GuacClientFactory } from "@/lib/desktop/session";
import type { TerminalFactory } from "@/lib/terminal/session";
import { TerminalStore, type TerminalStoreSnapshot } from "@/lib/terminal/store";

const TerminalContext = React.createContext<TerminalStore | null>(null);

const noSubscribe = () => () => {};
const zero = () => 0;

/**
 * Holds this browser tab's terminals and desktops for the pages of the app, so they outlive page changes. While one is
 * connected, the browser asks before the page is reloaded or closed, which would end it.
 */
export function TerminalProvider({
  children,
  createTerminal,
  createGuacClient,
}: {
  children: React.ReactNode;
  createTerminal?: TerminalFactory;
  createGuacClient?: GuacClientFactory;
}) {
  const [store] = React.useState(() => new TerminalStore({ createTerminal, createGuacClient }));

  React.useEffect(() => {
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (store.connectedCount() > 0) event.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      store.dispose();
    };
  }, [store]);

  return <TerminalContext.Provider value={store}>{children}</TerminalContext.Provider>;
}

export function useTerminalStore(): TerminalStore {
  const store = React.useContext(TerminalContext);
  if (store === null) throw new Error("useTerminalStore must be used within a TerminalProvider.");
  return store;
}

/** The terminals and the active tab, re-rendering on every change. */
export function useTerminals(): TerminalStoreSnapshot {
  const store = useTerminalStore();
  return React.useSyncExternalStore(
    React.useCallback((listener: () => void) => store.subscribe(listener), [store]),
    () => store.snapshot(),
    () => store.snapshot(),
  );
}

/** How many terminals and desktops are connected; 0 outside a provider. */
export function useOpenTerminalCount(): number {
  const store = React.useContext(TerminalContext);
  return React.useSyncExternalStore(
    React.useCallback((listener: () => void) => (store === null ? noSubscribe() : store.subscribe(listener)), [store]),
    store === null ? zero : () => store.connectedCount(),
    zero,
  );
}
