"use client";

import { KeyRound } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import {
  ApprovalActions,
  CODE_REFUSALS,
  CommandEditor,
  errorText,
  refusalText,
} from "@/components/assistant/approval-actions";
import { DiffLines, FileDiff } from "@/components/assistant/file-diff";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useViewReport } from "@/hooks/use-view-report";
import type { Execution, Proposal, ProposalState, ServerApproval, Step } from "@/lib/assistant/api";
import { lineDiff } from "@/lib/assistant/diff";
import { riskOf } from "@/lib/assistant/risk";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

/** A proposal drawn inside the chat: what it would do, where and with which secrets, its decision and its result. */

/** A decision call answers null when it was taken, or what it was refused with. */
type Decide<A extends unknown[]> = (id: string, ...args: A) => Promise<unknown | null>;

type Props = {
  proposal: Proposal;
  onApprove: Decide<[code: string | null]>;
  onEdit: Decide<[step: number, command: string]>;
  onReject: Decide<[reason: string]>;
};

export const STATE_LABELS: Record<ProposalState, string> = {
  waiting: "Waiting",
  approved: "Approved",
  run: "Run",
  rejected: "Rejected",
  expired: "Expired",
  withdrawn: "Withdrawn",
};

const BOX = "overflow-x-auto rounded border border-line bg-surface-2 p-2 font-mono text-xs whitespace-pre-wrap";

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** The command with each use of a step secret's variable (`$NAME` or `${NAME}`) in a mark. */
function highlighted(command: string, secrets: Step["secrets"]): ReactNode[] {
  const names = secrets.flatMap((s) => (s.env_var ? [escapeRegExp(s.env_var)] : []));
  if (names.length === 0) return [command];
  const any = names.join("|");
  const uses = new RegExp(`\\$\\{(?:${any})\\}|\\$(?:${any})(?![A-Za-z0-9_])`, "g");
  const pieces: ReactNode[] = [];
  let at = 0;
  for (const use of command.matchAll(uses)) {
    if (use.index > at) pieces.push(command.slice(at, use.index));
    pieces.push(
      <mark key={use.index} className="rounded-sm bg-amber/20 px-0.5 text-amber-ink">
        {use[0]}
      </mark>,
    );
    at = use.index + use[0].length;
  }
  if (at < command.length) pieces.push(command.slice(at));
  return pieces;
}

function ServerResult({ server, run }: { server: ServerApproval; run: Execution }) {
  const [open, setOpen] = useState(false);
  let status: ReactNode = null;
  if (run.timed_out) status = <span className="text-pink-ink">timed out</span>;
  else if (run.exit_status !== null)
    status = (
      <span className={run.exit_status === 0 ? "text-green-ink" : "text-pink-ink"}>exit {run.exit_status}</span>
    );
  else if (run.error !== null) status = <span className="text-pink-ink">{run.error}</span>;
  return (
    <div data-testid="server-result" className="flex flex-col gap-1 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono">{server.server_name}</span>
        {status}
        {run.output !== null && (
          <Button variant="ghost" size="sm" className="h-6 px-2" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Hide output" : "Show output"}
          </Button>
        )}
      </div>
      {open && run.output !== null && (
        <pre data-testid="server-output" className={BOX}>
          {run.output}
          {run.truncated && <span className="block text-muted-foreground">(output cut)</span>}
        </pre>
      )}
    </div>
  );
}

function StepView({ step, numbered, editor }: { step: Step; numbered: boolean; editor: ReactNode }) {
  const edited = step.servers.find((s) => s.edited_by !== null && s.history.length > 0);
  const risk = riskOf(step.risk_class);
  const results = step.servers.flatMap((s) => (s.execution !== null ? [{ server: s, run: s.execution }] : []));
  return (
    <section className="flex flex-col gap-2">
      {numbered && (
        <p className="flex items-center gap-2 text-xs font-medium">
          <span>Step {step.number}</span>
          <span className={risk.text}>{risk.label}</span>
        </p>
      )}
      {editor ??
        (step.command !== null && (
          <pre data-testid="step-command" className={BOX}>
            {highlighted(step.command, step.secrets)}
          </pre>
        ))}
      {step.file_write !== null && <FileDiff fileWrite={step.file_write} />}
      {edited !== undefined && step.command !== null && (
        <div className="flex flex-col gap-1">
          <p className="text-xs text-muted-foreground">Edited by {edited.edited_by}</p>
          {/* The history is newest first: its last entry is the agent's own command. */}
          <DiffLines testId="edit-diff" lines={lineDiff(edited.history.at(-1)!.command, step.command)} />
        </div>
      )}
      {step.secret_names.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {step.secret_names.map((name) => (
            <Badge key={name} data-testid="secret-chip" variant="outline" className="font-mono normal-case">
              <KeyRound aria-hidden />
              {name}
            </Badge>
          ))}
        </div>
      )}
      {results.map(({ server, run }) => (
        <ServerResult key={server.approval_id} server={server} run={run} />
      ))}
    </section>
  );
}

const TIME_FORMAT = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });

/** The longest wait `setTimeout` keeps: a later deadline is looked at again then. */
const MAX_WAIT = 2 ** 31 - 1;

/**
 * Whether a waiting proposal's deadline has passed. The card changes at the deadline itself: the sweeper that marks
 * the rows expired may come later, and an approval by then is refused anyway.
 */
function useLapsed(waiting: boolean, expiresAt: string | null): boolean {
  const deadline = expiresAt === null ? null : Date.parse(expiresAt);
  const [lapsed, setLapsed] = useState<number | null>(null);
  useEffect(() => {
    if (!waiting || deadline === null) return;
    let timer: ReturnType<typeof setTimeout>;
    const check = () => {
      const left = deadline - Date.now();
      if (left <= 0) setLapsed(deadline);
      else timer = setTimeout(check, Math.min(left, MAX_WAIT));
    };
    check();
    return () => clearTimeout(timer);
  }, [waiting, deadline]);
  return waiting && deadline !== null && lapsed === deadline;
}

/** What became of a decided proposal, in one line. */
function outcome(proposal: Proposal, state: ProposalState, group: string): string | null {
  switch (state) {
    case "approved":
      return `Approved by ${proposal.approvers.join(", ")}, running`;
    case "rejected": {
      const row = proposal.steps.flatMap((s) => s.servers).find((s) => s.rejected_by !== null);
      if (row === undefined) return "Rejected.";
      return row.reason ? `Rejected by ${row.rejected_by}: ${row.reason}` : `Rejected by ${row.rejected_by}.`;
    }
    case "expired":
      return refusalText("expired", group);
    case "withdrawn":
      return refusalText("withdrawn", group);
    default:
      return null;
  }
}

export function ApprovalCard({ proposal, onApprove, onEdit, onReject }: Props) {
  // The drafts of the editable steps' commands while the card is being edited, by step number.
  const [editing, setEditing] = useState<Record<number, string> | null>(null);
  const [editErrors, setEditErrors] = useState<Record<number, string>>({});
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const [code, setCode] = useState("");
  const [codeError, setCodeError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const { id, reader } = proposal;
  const group = proposal.server_group_name ?? "this group";
  const risk = riskOf(proposal.risk_class);
  const lapsed = useLapsed(proposal.state === "waiting", proposal.expires_at);
  const state: ProposalState = lapsed ? "expired" : proposal.state;
  const waiting = state === "waiting";
  const viewRef = useViewReport(id, waiting);
  const editable = reader.may_edit ? proposal.steps.filter((s) => s.editable && s.command !== null) : [];
  const isEditing = waiting && editing !== null;
  const line = outcome(proposal, state, group);

  async function call(decide: () => Promise<unknown | null>): Promise<unknown | null> {
    setBusy(true);
    setError(null);
    setCodeError(null);
    try {
      return await decide();
    } finally {
      setBusy(false);
    }
  }

  async function approve() {
    const given = code.trim();
    if (reader.code_needed && given === "") {
      setCodeError(refusalText("code_required", group));
      return;
    }
    const e = await call(() => onApprove(id, reader.code_needed ? given : null));
    if (e === null) {
      setCode("");
    } else if (e instanceof ApiError && CODE_REFUSALS.includes(e.detail)) {
      setCodeError(errorText(e, group));
    } else {
      setError(errorText(e, group));
    }
  }

  function startEdit() {
    setEditErrors({});
    setEditing(Object.fromEntries(editable.map((s) => [s.number, s.command ?? ""])));
  }

  async function saveEdit() {
    if (editing === null) return;
    setEditErrors({});
    for (const step of editable) {
      const draft = editing[step.number];
      if (draft === undefined || draft === step.command) continue;
      const e = await call(() => onEdit(id, step.number, draft));
      if (e !== null) {
        setEditErrors({ [step.number]: errorText(e, group) });
        return;
      }
    }
    setEditing(null);
  }

  async function confirmReject() {
    const e = await call(() => onReject(id, reason.trim()));
    if (e === null) {
      setRejecting(false);
      setReason("");
    } else {
      setError(errorText(e, group));
    }
  }

  function cancel() {
    setEditing(null);
    setEditErrors({});
    setRejecting(false);
    setError(null);
  }

  return (
    <article
      ref={viewRef}
      data-testid="approval-card"
      aria-label={`Proposal ${proposal.tool}`}
      className={cn("flex flex-col gap-3 rounded-md border border-l-4 bg-card p-3 text-sm", risk.border)}
    >
      <header className="flex flex-wrap items-center gap-2">
        <Badge variant="outline" className={cn(risk.text, risk.bg, risk.border)}>
          {risk.label}
        </Badge>
        <span className="font-mono text-xs">{proposal.tool}</span>
        <span className="text-xs text-muted-foreground">
          on <span className="font-mono">{proposal.servers.join(", ")}</span>
          {proposal.server_group_name && <> in {proposal.server_group_name}</>}
        </span>
        <Badge variant="outline" className="ml-auto">
          {STATE_LABELS[state]}
        </Badge>
      </header>
      {waiting && proposal.expires_at !== null && (
        <p className="text-xs text-muted-foreground">
          Expires at <time dateTime={proposal.expires_at}>{TIME_FORMAT.format(new Date(proposal.expires_at))}</time>
        </p>
      )}
      {(proposal.reason || proposal.expected_effect || proposal.undo) && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
          {proposal.reason && (
            <>
              <dt className="text-muted-foreground">Why</dt>
              <dd>{proposal.reason}</dd>
            </>
          )}
          {proposal.expected_effect && (
            <>
              <dt className="text-muted-foreground">Effect</dt>
              <dd>{proposal.expected_effect}</dd>
            </>
          )}
          {proposal.undo && (
            <>
              <dt className="text-muted-foreground">Undo</dt>
              <dd>{proposal.undo}</dd>
            </>
          )}
        </dl>
      )}
      {proposal.steps.map((step) => (
        <StepView
          key={step.number}
          step={step}
          numbered={proposal.steps.length > 1}
          editor={
            isEditing && editing[step.number] !== undefined ? (
              <CommandEditor
                step={step.number}
                value={editing[step.number]}
                error={editErrors[step.number] ?? null}
                onChange={(value) => setEditing({ ...editing, [step.number]: value })}
              />
            ) : null
          }
        />
      ))}
      {line !== null && <p className="text-xs text-muted-foreground">{line}</p>}
      {error !== null && (
        <p role="alert" className="text-xs text-pink-ink">
          {error}
        </p>
      )}
      {waiting && (
        <ApprovalActions
          reader={reader}
          group={group}
          busy={busy}
          canEdit={editable.length > 0}
          editing={isEditing}
          rejecting={rejecting}
          reason={reason}
          code={code}
          codeError={codeError}
          onCode={setCode}
          onReason={setReason}
          onApprove={approve}
          onEdit={startEdit}
          onSaveEdit={saveEdit}
          onReject={() => setRejecting(true)}
          onConfirmReject={confirmReject}
          onCancel={cancel}
        />
      )}
    </article>
  );
}
