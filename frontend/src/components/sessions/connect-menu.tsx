"use client";

import { Bot, ChevronDown, Monitor, Plus, ScrollText, SquareTerminal } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { DesktopConnectDialog } from "@/components/desktop/desktop-connect-dialog";
import { SourceDialog } from "@/components/logs/source-dialog";
import { ConnectDialog } from "@/components/terminal/connect-dialog";
import { useTerminalStore } from "@/components/terminal/terminal-provider";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { CHAT_TABS_FULL_TEXT } from "@/lib/assistant/tab";
import { DEFAULT_SETTINGS, type LogSource } from "@/lib/logs/sources";
import { LOG_TABS_FULL_TEXT } from "@/lib/logs/tab";
import { connectOptions, type DesktopOption, type Server } from "@/lib/servers";

type Dialog = "terminal" | "desktop" | "logs";

/** Why a desktop the person may open cannot open yet. */
const DESKTOP_NEEDS: Record<Exclude<DesktopOption, "ready">, string> = {
  no_account: "Needs a desktop account",
  not_pinned: "Needs a pinned certificate",
};

/**
 * What can be opened on a server: a terminal, its desktop and its logs, each through its dialog, and a chat about it,
 * then shown on the Sessions page. "connect" with nothing to open: no menu at all. "plus" is the tab strip's +: it
 * opens the new tab beside the shown ones, and always offers another server.
 */
export function ConnectMenu({ server, variant, onOpenChange, onDialogChange }: {
  /** None: nothing to open on (the + still offers another server). */
  server: Server | null;
  variant: "connect" | "plus";
  onOpenChange?: (open: boolean) => void;
  /** A dialog opened or closed: the server page pauses its refresh meanwhile. */
  onDialogChange?: (open: boolean) => void;
}) {
  const router = useRouter();
  const store = useTerminalStore();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  // The kind of tab that could not open because five of its kind are open.
  const [full, setFull] = useState<"logs" | "chat" | null>(null);
  const beside = variant === "plus";

  const options = server === null ? null : connectOptions(server);
  const any = options !== null && (options.terminal || options.desktop !== null || options.logs);
  if (!beside && !any) return null;

  function show(to: Dialog | null) {
    setDialog(to);
    if (to !== null) setFull(null);
    onDialogChange?.(to !== null);
  }

  function addLogs(added: LogSource[]) {
    const result = store.openLogs({ sources: added, settings: DEFAULT_SETTINGS }, { beside });
    if (result.ok) router.push("/sessions");
    else setFull("logs");
  }

  function addChat(about: Server) {
    const result = store.openChat({ about: { serverId: about.id, serverName: about.name } }, { beside });
    if (result.ok) router.push("/sessions");
    else setFull("chat");
  }

  const shown = (which: Dialog) => (open: boolean) => show(open ? which : null);

  return (
    <>
      <DropdownMenu onOpenChange={onOpenChange}>
        <DropdownMenuTrigger asChild>
          {beside ? (
            <Button variant="ghost" size="icon-sm" aria-label="Open beside">
              <Plus aria-hidden />
            </Button>
          ) : (
            <Button>
              Connect
              <ChevronDown aria-hidden />
            </Button>
          )}
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          {beside && server !== null && <DropdownMenuLabel>On {server.name}</DropdownMenuLabel>}
          {options?.terminal && (
            <DropdownMenuItem onSelect={() => show("terminal")}>
              <SquareTerminal aria-hidden />
              Terminal
            </DropdownMenuItem>
          )}
          {options && options.desktop !== null && (
            <DropdownMenuItem disabled={options.desktop !== "ready"} onSelect={() => show("desktop")}>
              <Monitor aria-hidden />
              <span className="flex flex-col">
                Desktop
                {options.desktop !== "ready" && (
                  <span className="text-xs text-muted-foreground">{DESKTOP_NEEDS[options.desktop]}</span>
                )}
              </span>
            </DropdownMenuItem>
          )}
          {options?.logs && (
            <DropdownMenuItem onSelect={() => show("logs")}>
              <ScrollText aria-hidden />
              Logs
            </DropdownMenuItem>
          )}
          {server !== null && (
            <DropdownMenuItem onSelect={() => addChat(server)}>
              <Bot aria-hidden />
              Assistant
            </DropdownMenuItem>
          )}
          {beside && (
            <>
              {server !== null && <DropdownMenuSeparator />}
              <DropdownMenuItem asChild>
                <Link href="/servers">Another server…</Link>
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {full !== null && (
        <p role="alert" className="text-sm text-destructive">
          {full === "logs" ? LOG_TABS_FULL_TEXT : CHAT_TABS_FULL_TEXT}
        </p>
      )}
      {server !== null && options?.terminal && (
        <ConnectDialog server={server} open={dialog === "terminal"} onOpenChange={shown("terminal")} beside={beside} />
      )}
      {server !== null && options?.desktop === "ready" && (
        <DesktopConnectDialog
          server={server}
          open={dialog === "desktop"}
          onOpenChange={shown("desktop")}
          beside={beside}
        />
      )}
      {server !== null && options?.logs && (
        <SourceDialog
          open={dialog === "logs"}
          onOpenChange={shown("logs")}
          servers={[server]}
          serverId={server.id}
          current={[]}
          onAdd={addLogs}
        />
      )}
    </>
  );
}
