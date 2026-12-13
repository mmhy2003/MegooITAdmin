"use client";

import { useId } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { forbiddenRuleOf, type Reader } from "@/lib/assistant/api";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

/** The decision buttons of an approval card, its inputs (code, reason, edited command) and its refusal texts. */

/** The longest reason a rejection may carry, as the API allows it. */
export const MAX_REASON = 500;

const REFUSALS: Record<string, string> = {
  not_an_approver: "Only the Owner or an Admin of {group} can approve this.",
  own_session_not_allowed: "{group} does not count approvals from the person whose agent session proposed it.",
  second_approver_needed: "You gave the first approval. Another person must give the second.",
  server_removed: "A server of this proposal was removed.",
  expired: "This proposal expired.",
  withdrawn: "The agent withdrew this proposal.",
  already_decided: "Someone decided this proposal already.",
  wrong_code: "That code is wrong.",
  locked: "Too many wrong codes. Your account is locked for now.",
  code_required: "Enter the code from your authenticator.",
  allowlisted: "An allowlist entry covers this step on some servers, so it cannot be edited.",
  vault_unavailable: "The code could not be checked. Try again.",
};

/** The refusals about the authenticator code, which are shown at its input. */
export const CODE_REFUSALS = ["wrong_code", "locked", "code_required", "vault_unavailable"];

/** The text of a refusal key such as `expired`; a key without a text is shown as it is. */
export function refusalText(key: string, group: string): string {
  return Object.hasOwn(REFUSALS, key) ? REFUSALS[key].replace("{group}", group) : key;
}

/** The text of what a decision call answered: a forbidden command names its rule, an API refusal its text. */
export function errorText(e: unknown, group: string): string {
  const rule = forbiddenRuleOf(e);
  if (rule !== null) return `This command is forbidden (${rule}).`;
  if (e instanceof ApiError) return refusalText(e.detail, group);
  return e instanceof Error ? e.message : String(e);
}

const TEXTAREA = cn(
  "w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs outline-none",
  "transition-[color,box-shadow] placeholder:text-muted-foreground md:text-sm dark:bg-input/30",
  "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
  "aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40",
);

/** The textarea of one step's command while the card is being edited, with the API's refusal under it. */
type EditorProps = { step: number; value: string; error: string | null; onChange: (value: string) => void };

export function CommandEditor({ step, value, error, onChange }: EditorProps) {
  const errorId = useId();
  return (
    <div className="flex flex-col gap-1">
      <textarea
        aria-label={`Command of step ${step}`}
        rows={Math.min(6, value.split("\n").length + 1)}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-invalid={error !== null || undefined}
        aria-describedby={error !== null ? errorId : undefined}
        className={cn(TEXTAREA, "font-mono")}
        spellCheck={false}
      />
      {error !== null && (
        <p id={errorId} className="text-xs text-pink-ink">
          {error}
        </p>
      )}
    </div>
  );
}

type Props = {
  reader: Reader;
  group: string;
  busy: boolean;
  /** At least one step's command may be edited by this reader. */
  canEdit: boolean;
  editing: boolean;
  rejecting: boolean;
  reason: string;
  code: string;
  codeError: string | null;
  onCode: (code: string) => void;
  onReason: (reason: string) => void;
  onApprove: () => void;
  onEdit: () => void;
  onSaveEdit: () => void;
  onReject: () => void;
  onConfirmReject: () => void;
  onCancel: () => void;
};

export function ApprovalActions(props: Props) {
  const { reader, busy } = props;
  const codeId = useId();
  const codeErrorId = useId();
  const reasonId = useId();
  const reasonHintId = useId();

  if (props.editing) {
    return (
      <div className="flex flex-wrap gap-2">
        <Button size="sm" disabled={busy} onClick={props.onSaveEdit}>
          Save edit
        </Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    );
  }

  if (props.rejecting) {
    const reason = props.reason.trim();
    const tooLong = reason.length > MAX_REASON;
    return (
      <div className="flex flex-col gap-2">
        <Label htmlFor={reasonId}>Reason</Label>
        <textarea
          id={reasonId}
          rows={2}
          value={props.reason}
          onChange={(e) => props.onReason(e.target.value)}
          aria-describedby={reasonHintId}
          aria-invalid={tooLong || undefined}
          placeholder="The agent reads it and may propose something else."
          className={TEXTAREA}
        />
        <p id={reasonHintId} className={cn("text-xs", tooLong ? "text-pink-ink" : "text-muted-foreground")}>
          {reason.length}/{MAX_REASON}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="destructive"
            disabled={busy || reason === "" || tooLong}
            onClick={props.onConfirmReject}
          >
            Reject proposal
          </Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={props.onCancel}>
            Cancel
          </Button>
        </div>
      </div>
    );
  }

  const asksCode = reader.may_approve && reader.code_needed;
  return (
    <div className="flex flex-col gap-2">
      {reader.blocked_by !== null && (
        <p className="text-xs text-muted-foreground">{refusalText(reader.blocked_by, props.group)}</p>
      )}
      {reader.approvals_needed > 1 && (
        <p className="text-xs text-muted-foreground">
          {reader.approvals_given} of {reader.approvals_needed} approvals
        </p>
      )}
      {asksCode && (
        <div className="flex flex-col gap-1">
          <Label htmlFor={codeId}>Authenticator code</Label>
          <Input
            id={codeId}
            value={props.code}
            onChange={(e) => props.onCode(e.target.value)}
            inputMode="numeric"
            autoComplete="one-time-code"
            className="w-40 font-mono"
            aria-invalid={props.codeError !== null || undefined}
            aria-describedby={props.codeError !== null ? codeErrorId : undefined}
          />
          {props.codeError !== null && (
            <p id={codeErrorId} className="text-xs text-pink-ink">
              {props.codeError}
            </p>
          )}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        {reader.may_approve && (
          <Button size="sm" disabled={busy} onClick={props.onApprove}>
            Approve
          </Button>
        )}
        {props.canEdit && (
          <Button size="sm" variant="outline" disabled={busy} onClick={props.onEdit}>
            Edit command
          </Button>
        )}
        {reader.may_reject && (
          <Button size="sm" variant="outline" disabled={busy} onClick={props.onReject}>
            Reject
          </Button>
        )}
      </div>
    </div>
  );
}
