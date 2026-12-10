"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Alert } from "@/components/ui/alert";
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
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { ApiError } from "@/lib/api";
import {
  type ApprovalPolicy,
  approverWarning,
  DESTRUCTIVE_LABELS,
  type DestructiveApproval,
  readApprovalPolicy,
  saveApprovalPolicy,
} from "@/lib/approvals";
import { messageFor } from "@/lib/auth/messages";

type Group = { id: string; name: string };

type Props = {
  group: Group | null;
  /** How many people may approve in the group (its Admins and the Owner), or null when it is not known. */
  approvers: number | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
};

const RULES: { value: DestructiveApproval; help: string }[] = [
  { value: "one_with_code", help: "One Admin or the Owner approves, with an authenticator code." },
  { value: "two_approvers", help: "Two different people approve." },
  { value: "two_approvers_with_codes", help: "Two different people approve, each with an authenticator code." },
];

/** The Owner sets what approving a group's destructive proposals needs, and whether own-session approvals count. */
export function ApprovalPolicyDialog({ group, approvers, open, onOpenChange }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the group, and unmounted when closed, so it always reads the group's policy afresh. */}
        {group && (
          <PolicyBody key={group.id} group={group} approvers={approvers} onDone={() => onOpenChange(false)} />
        )}
      </DialogContent>
    </Dialog>
  );
}

function PolicyBody({ group, approvers, onDone }: { group: Group; approvers: number | null; onDone: () => void }) {
  const [saved, setSaved] = useState<ApprovalPolicy | null>(null);
  const [rule, setRule] = useState<DestructiveApproval>("two_approvers_with_codes");
  const [ownSession, setOwnSession] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    readApprovalPolicy(group.id).then(
      (policy) => {
        setSaved(policy);
        setRule(policy.destructive_approval);
        setOwnSession(policy.own_session_approvals);
      },
      (e: unknown) => setError(messageFor(e instanceof ApiError ? e.detail : "error")),
    );
  }, [group.id]);

  const policy: ApprovalPolicy = { destructive_approval: rule, own_session_approvals: ownSession };
  const unchanged = JSON.stringify(policy) === JSON.stringify(saved);
  const warning = approverWarning(policy, approvers);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await saveApprovalPolicy(group.id, policy);
      onDone();
    } catch (e) {
      // Saved meanwhile, by another tab: the policy is as asked.
      if (e instanceof ApiError && e.detail === "no_change") return onDone();
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Approvals of {group.name}</DialogTitle>
        <DialogDescription>
          What approving a destructive proposal on this group&apos;s servers needs. Applies to new approvals.
        </DialogDescription>
      </DialogHeader>
      {error && <Alert variant="destructive">{error}</Alert>}
      {saved && (
        <form onSubmit={submit} noValidate className="grid gap-4">
          <div className="space-y-2">
            <h3 id="approval-rule" className="text-sm font-medium">
              Destructive proposals
            </h3>
            <RadioGroup
              aria-labelledby="approval-rule"
              value={rule}
              onValueChange={(r) => setRule(r as DestructiveApproval)}
            >
              {RULES.map(({ value, help }) => (
                <div key={value} className="flex items-start gap-2">
                  <RadioGroupItem
                    id={`approval-rule-${value}`}
                    value={value}
                    aria-describedby={`approval-rule-${value}-hint`}
                    className="mt-0.5"
                  />
                  <div className="space-y-0.5">
                    <Label htmlFor={`approval-rule-${value}`} className="font-normal">
                      {DESTRUCTIVE_LABELS[value]}
                    </Label>
                    <p id={`approval-rule-${value}-hint`} className="text-sm text-muted-foreground">
                      {help}
                    </p>
                  </div>
                </div>
              ))}
            </RadioGroup>
            {warning && <Alert>{warning}</Alert>}
          </div>
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Switch
                id="approval-own-session"
                aria-describedby="approval-own-session-hint"
                checked={ownSession}
                onCheckedChange={setOwnSession}
              />
              <Label htmlFor="approval-own-session">A person may approve proposals from their own agent session</Label>
            </div>
            <p id="approval-own-session-hint" className="text-sm text-muted-foreground">
              Such approvals are marked in the audit log.
            </p>
          </div>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline">
                Cancel
              </Button>
            </DialogClose>
            <Button type="submit" disabled={busy || unchanged}>
              Save
            </Button>
          </DialogFooter>
        </form>
      )}
    </>
  );
}
