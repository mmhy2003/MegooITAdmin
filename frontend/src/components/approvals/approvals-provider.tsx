"use client";

import * as React from "react";
import { InboxSocket } from "@/lib/inbox/socket";

type InboxState = { count: number; stamp: string | null };

const NOTHING_YET: InboxState = { count: 0, stamp: null };
const ApprovalsContext = React.createContext<InboxState>(NOTHING_YET);

/** Listens to the inbox socket for the pages of the app: the sidebar number and when the inbox changed. */
export function ApprovalsProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = React.useState<InboxState>(NOTHING_YET);

  React.useEffect(() => {
    const socket = new InboxSocket({
      onMessage: (m) => {
        if (m.type === "inbox") setState({ count: m.count, stamp: m.stamp });
      },
    });
    return () => socket.close();
  }, []);

  return <ApprovalsContext.Provider value={state}>{children}</ApprovalsContext.Provider>;
}

/** How many proposals the person can approve now; 0 until the socket says, and outside a provider. */
export function usePendingApprovals(): number {
  return React.useContext(ApprovalsContext).count;
}

/** A stamp that differs whenever the person's waiting proposals differ; null until the socket says. */
export function useInboxStamp(): string | null {
  return React.useContext(ApprovalsContext).stamp;
}
