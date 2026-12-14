"use client";

import { ArrowLeft, MessageSquare } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApprovalCard } from "@/components/assistant/approval-card";
import { Button } from "@/components/ui/button";
import { approveProposal, editCommand, type Proposal, readProposal, rejectProposal } from "@/lib/assistant/api";
import { ApiError } from "@/lib/api";

/** One proposal of the inbox on its approval card, read again whenever the inbox changes. */

type Props = {
  id: string;
  /** The inbox socket's stamp: each new one reads the proposal again. */
  stamp: string | null;
  /** The Owner and Auditors may open any agent session's chat. */
  canOpenAnyChat: boolean;
  onBack?: () => void;
  onLoaded?: (proposal: Proposal) => void;
};

/** How often an approved proposal is read again until it has run. */
const RUN_POLL_MS = 2000;

type Read = { id: string; proposal: Proposal } | { id: string; error: unknown };

function isUnreadable(e: unknown): boolean {
  return e instanceof ApiError && (e.status === 404 || e.status === 403);
}

export function ProposalPane({ id, stamp, canOpenAnyChat, onBack, onLoaded }: Props) {
  const [read, setRead] = useState<Read | null>(null);
  const loaded = useRef(onLoaded);
  useEffect(() => {
    loaded.current = onLoaded;
  });

  /** Reads the proposal; `live` says whether the answer is still wanted when it arrives. */
  const load = useCallback(
    (live: () => boolean) =>
      readProposal(id).then(
        (proposal) => {
          if (!live()) return;
          setRead({ id, proposal });
          loaded.current?.(proposal);
        },
        (error: unknown) => {
          if (live()) setRead({ id, error });
        },
      ),
    [id],
  );

  useEffect(() => {
    let live = true;
    void load(() => live);
    return () => {
      live = false;
    };
  }, [load, stamp]);

  const current = read !== null && read.id === id ? read : null;
  const proposal = current !== null && "proposal" in current ? current.proposal : null;

  // Keyed on each read, not on the proposal, so every answer that is still approved schedules the next read.
  useEffect(() => {
    if (proposal?.state !== "approved") return;
    let live = true;
    const timer = setTimeout(() => void load(() => live), RUN_POLL_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [load, current, proposal?.state]);

  /** A decision's answer replaces the proposal; a refusal goes back to the card. */
  function answered(decision: Promise<Proposal>): Promise<unknown | null> {
    return decision.then(
      (answer) => {
        setRead({ id, proposal: answer });
        return null;
      },
      (error: unknown) => error,
    );
  }

  return (
    <section aria-label="Proposal" className="flex min-w-0 flex-col gap-3">
      {(onBack !== undefined || (proposal !== null && (proposal.own_session || canOpenAnyChat))) && (
        <div className="flex items-center gap-2">
          {onBack !== undefined && (
            <Button type="button" size="sm" variant="ghost" onClick={onBack}>
              <ArrowLeft aria-hidden />
              Back to the list
            </Button>
          )}
          {proposal !== null && (proposal.own_session || canOpenAnyChat) && (
            <Button asChild size="sm" variant="ghost" className="ml-auto">
              <Link href={`/assistant?session=${proposal.agent_session_id}`}>
                <MessageSquare aria-hidden />
                Open the chat
              </Link>
            </Button>
          )}
        </div>
      )}
      {current !== null && "error" in current && (
        <p className="text-sm text-muted-foreground">
          {isUnreadable(current.error)
            ? "This proposal does not exist, or you may not read it."
            : "The proposal could not be read. Try again later."}
        </p>
      )}
      {proposal !== null && (
        <ApprovalCard
          key={proposal.id}
          proposal={proposal}
          onApprove={(pid, code) => answered(approveProposal(pid, code))}
          onEdit={(pid, step, command) => answered(editCommand(pid, step, command))}
          onReject={(pid, reason) => answered(rejectProposal(pid, reason))}
        />
      )}
    </section>
  );
}
