"use client";

import { ExternalLink } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ApprovalCard, STATE_LABELS } from "@/components/assistant/approval-card";
import { Composer } from "@/components/assistant/composer";
import type { SecretDialogContext } from "@/components/assistant/findings-panel";
import { GivenLine } from "@/components/assistant/given-line";
import { AgentMessage, PartialReply, UserMessage } from "@/components/assistant/message";
import { BlockedLine, ToolLine } from "@/components/assistant/tool-line";
import { WriteUpBlock } from "@/components/assistant/write-up-block";
import type { Me } from "@/components/profile/profile-page";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { ServerGroup } from "@/lib/access";
import {
  listProfiles,
  type PickableProfile,
  type Proposal,
  type ProposalSummary,
  readProposal,
  type SessionHeader,
  type TranscriptRow,
} from "@/lib/assistant/api";
import type { Chat } from "@/lib/assistant/chat";
import { formatCost } from "@/lib/assistant/cost";
import { riskOf } from "@/lib/assistant/risk";
import { timeline, type TimelineItem } from "@/lib/assistant/timeline";
import { messageFor } from "@/lib/auth/messages";
import { secretScopes } from "@/lib/secrets";
import type { Server } from "@/lib/servers";
import { cn } from "@/lib/utils";

type Props = {
  chat: Chat;
  /** On the Assistant page or as a chat tab of Sessions: each offers to open the chat in the other. */
  place: "page" | "tab";
  /** Another person's session, read by the Owner or an Auditor: no input and no decisions. */
  readOnly: boolean;
  onOpenInSessions?: () => void;
  /** Leave an ended session for a new chat. */
  onNewChat?: () => void;
  /** A moment to open the transcript at: its first item at or after it, else its end. */
  at?: string;
};

export const REFUSED_TEXT = "This agent session does not exist, or you cannot see it.";

/** What a reader who may not decide sees of a proposal: its state and its result, never a button. */
function readOnlyOf(proposal: Proposal): Proposal {
  return {
    ...proposal,
    reader: { ...proposal.reader, may_approve: false, may_edit: false, may_reject: false, blocked_by: null },
  };
}

function isFull(proposal: ProposalSummary | Proposal): proposal is Proposal {
  return "steps" in proposal;
}

function ConversationHeader(props: {
  session: SessionHeader | null;
  sessionId: string | null;
  reconnecting: boolean;
  readOnly: boolean;
  place: Props["place"];
  onOpenInSessions?: () => void;
  onEnd: () => void;
}) {
  const { session, sessionId } = props;
  const turn = session?.turn_in_progress ?? false;
  return (
    <div
      data-testid="conversation-header"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line p-3"
    >
      <h2 className="min-w-0 truncate font-semibold">{session?.title ?? "New chat"}</h2>
      {session && (
        <span className="text-xs text-muted-foreground">
          {session.profile_name}
          {session.model && <span className="font-mono"> · {session.model}</span>}
        </span>
      )}
      {session && (
        <span className="font-mono text-xs text-muted-foreground">
          {session.input_tokens} in · {session.output_tokens} out
          {session.cost_microusd !== null && <> · {formatCost(session.cost_microusd)}</>}
        </span>
      )}
      {props.reconnecting && (
        <Badge variant="outline" className="border-amber text-amber-ink">
          Reconnecting
        </Badge>
      )}
      <span className="ml-auto flex items-center gap-2">
        {sessionId !== null && props.place === "page" && props.onOpenInSessions && (
          <Button type="button" size="sm" variant="ghost" onClick={props.onOpenInSessions}>
            Open in Sessions
          </Button>
        )}
        {sessionId !== null && props.place === "tab" && (
          <Button asChild size="sm" variant="ghost">
            <Link href={`/assistant?session=${sessionId}`}>
              <ExternalLink aria-hidden />
              Open in Assistant
            </Link>
          </Button>
        )}
        {!props.readOnly && session !== null && session.ended_at === null && (
          <Button type="button" size="sm" variant="outline" disabled={turn} onClick={props.onEnd}>
            End
          </Button>
        )}
      </span>
    </div>
  );
}

/** A decided proposal the socket brought as a summary; its card is read when the person asks for it. */
function ProposalLine(props: {
  summary: ProposalSummary;
  card: (proposal: Proposal) => React.ReactNode;
}) {
  const { summary } = props;
  const [full, setFull] = useState<Proposal | null>(null);
  const [error, setError] = useState<string | null>(null);
  const risk = riskOf(summary.risk_class);
  if (full !== null) return props.card(full);
  return (
    <div className={cn("flex flex-wrap items-center gap-2 rounded-md border border-l-4 p-2 text-xs", risk.border)}>
      <Badge variant="outline" className={cn(risk.text, risk.bg, risk.border)}>
        {risk.label}
      </Badge>
      <span className="font-mono">{summary.tool}</span>
      <span className="text-muted-foreground">
        on <span className="font-mono">{summary.servers.join(", ")}</span>
      </span>
      <Badge variant="outline">{STATE_LABELS[summary.state]}</Badge>
      {error !== null && <span className="text-pink-ink">{messageFor(error)}</span>}
      <Button
        type="button"
        size="sm"
        variant="ghost"
        className="ml-auto"
        onClick={() =>
          readProposal(summary.id).then(setFull, (e: unknown) => setError(e instanceof ApiError ? e.detail : "error"))
        }
      >
        Show details
      </Button>
    </div>
  );
}

/** The scopes the New secret dialog may store a finding in, and the servers, read when it first opens. */
function useSecretContext(): { canStore: boolean; dialog: SecretDialogContext } {
  const [scopes, setScopes] = useState<{ platform: boolean; groups: { id: string; name: string }[] } | null>(null);
  const [servers, setServers] = useState<Server[]>([]);
  const serversRead = useRef(false);

  useEffect(() => {
    let live = true;
    Promise.all([apiFetch<Me>("/auth/me"), apiFetch<ServerGroup[]>("/server-groups")]).then(
      ([me, groups]) => {
        if (!live) return;
        const { platform, groupIds } = secretScopes(me.user.platform_role, me.grants, groups);
        const managed = groups.filter((g) => groupIds.includes(g.id)).map(({ id, name }) => ({ id, name }));
        setScopes({ platform, groups: managed });
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, []);

  const onOpen = useCallback(() => {
    if (serversRead.current) return;
    serversRead.current = true;
    apiFetch<Server[]>("/servers").then(setServers, () => {
      serversRead.current = false;
    });
  }, []);

  const canStore = scopes !== null && (scopes.platform || scopes.groups.length > 0);
  return { canStore, dialog: { groups: scopes?.groups ?? [], platform: scopes?.platform ?? false, servers, onOpen } };
}

/** When each transcript item happened: its row's time, a call's row's time, a card's proposal's time. */
function itemTimes(rows: TranscriptRow[], proposals: Record<string, ProposalSummary | Proposal>) {
  const byKey = new Map<string, string>();
  for (const row of rows) {
    byKey.set(`row-${row.seq}`, row.created_at);
    if (row.role !== "assistant") continue;
    for (const call of row.content.tool_calls) byKey.set(`call-${call.id}`, row.created_at);
  }
  for (const proposal of Object.values(proposals)) byKey.set(`card-${proposal.id}`, proposal.created_at);
  return byKey;
}

/** Once the transcript first shows items, scrolls the first at or after `at` into view, else the last. */
function useOpenAt(log: React.RefObject<HTMLDivElement | null>, at: string | undefined, shown: number) {
  const done = useRef(false);
  useEffect(() => {
    if (done.current || at === undefined || shown === 0 || log.current === null) return;
    done.current = true;
    const moment = Date.parse(at);
    const items = Array.from(log.current.querySelectorAll<HTMLElement>("[data-row-time]"));
    const first = items.find((item) => Date.parse(item.dataset.rowTime ?? "") >= moment);
    if (first !== undefined) first.scrollIntoView({ block: "center" });
    else items.at(-1)?.scrollIntoView({ block: "end" });
  }, [log, at, shown]);
}

/** The agent profiles a new chat may start with, read once the chat is new. */
function useProfiles(wanted: boolean): PickableProfile[] {
  const [profiles, setProfiles] = useState<PickableProfile[] | null>(null);
  useEffect(() => {
    if (!wanted || profiles !== null) return;
    let live = true;
    listProfiles().then(
      (list) => {
        if (live) setProfiles(list);
      },
      () => {
        if (live) setProfiles([]);
      },
    );
    return () => {
      live = false;
    };
  }, [wanted, profiles]);
  return profiles ?? [];
}

/** One chat: its header, the transcript with its cards, the partial reply and the write-ups, and the input. */
export function Conversation({ chat, place, readOnly, onOpenInSessions, onNewChat, at }: Props) {
  const snapshot = useSyncExternalStore(
    (listener) => chat.subscribe(listener),
    () => chat.snapshot(),
    () => chat.snapshot(),
  );
  const [ending, setEnding] = useState(false);
  const { canStore, dialog } = useSecretContext();
  const profiles = useProfiles(!readOnly && snapshot.sessionId === null);
  const { session, sessionId, rows, proposals, partial } = snapshot;
  const log = useRef<HTMLDivElement>(null);
  const items = snapshot.refused ? [] : timeline(rows, Object.values(proposals));
  useOpenAt(log, at, items.length);

  if (snapshot.refused) {
    return (
      <div className="p-6">
        <Alert variant="destructive">{REFUSED_TEXT}</Alert>
      </div>
    );
  }

  const times = itemTimes(rows, proposals);

  function card(proposal: Proposal) {
    return (
      <ApprovalCard
        proposal={readOnly ? readOnlyOf(proposal) : proposal}
        onApprove={(id, code) => chat.approve(id, code)}
        onEdit={(id, step, command) => chat.editCommand(id, step, command)}
        onReject={(id, reason) => chat.reject(id, reason)}
      />
    );
  }

  function draw(item: TimelineItem) {
    switch (item.kind) {
      case "user":
        return <UserMessage row={item.row} />;
      case "agent":
        return <AgentMessage text={item.text} />;
      case "read":
        return <ToolLine call={item.call} answer={item.answer} />;
      case "proposing":
        return <ToolLine call={item.call} answer={null} />;
      case "blocked":
        return <BlockedLine call={item.call} reason={item.reason} rule={item.rule} server={item.server} />;
      case "given":
        return <GivenLine entries={item.entries} />;
      case "note":
        return (
          <p className="text-center text-xs text-muted-foreground">
            <span className="font-mono">{item.event}</span>
            {item.reason && <> · {item.reason}</>}
          </p>
        );
      case "card": {
        const proposal = proposals[item.proposalId];
        if (proposal === undefined) return null;
        return isFull(proposal) ? card(proposal) : (
          <ProposalLine summary={proposal} card={card} />
        );
      }
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ConversationHeader
        session={session}
        sessionId={sessionId}
        reconnecting={snapshot.socket === "reconnecting"}
        readOnly={readOnly}
        place={place}
        onOpenInSessions={onOpenInSessions}
        onEnd={() => setEnding(true)}
      />
      <div
        ref={log}
        role="log"
        aria-label="Transcript"
        className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3"
      >
        {items.map((item) => (
          <div
            key={item.key}
            data-testid={`item-${item.kind === "proposing" ? "read" : item.kind}`}
            data-row-time={times.get(item.key)}
          >
            {draw(item)}
          </div>
        ))}
        {partial !== null && <PartialReply text={partial.text} late={partial.late} />}
        {session?.write_ups.map((writeUp) => (
          <WriteUpBlock key={writeUp.id} writeUp={writeUp} />
        ))}
      </div>
      {snapshot.error !== null && (
        <Alert variant="destructive" className="mx-3 mb-2 w-auto">
          {messageFor(snapshot.error)}
        </Alert>
      )}
      {!readOnly && (
        <Composer
          chat={chat}
          snapshot={snapshot}
          profiles={profiles}
          canStore={canStore}
          dialog={dialog}
          onNewChat={onNewChat}
        />
      )}
      <Dialog open={ending} onOpenChange={setEnding}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>End this agent session?</DialogTitle>
            <DialogDescription>The agent stops for good. You can still read the chat.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline">
                Cancel
              </Button>
            </DialogClose>
            <Button
              type="button"
              variant="destructive"
              onClick={() => {
                setEnding(false);
                void chat.end();
              }}
            >
              End session
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
