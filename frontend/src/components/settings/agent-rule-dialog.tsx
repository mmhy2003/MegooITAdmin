"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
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
import { type GroupRule, readGroupRule, saveGroupRule } from "@/lib/agent-profiles";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";

type Group = { id: string; name: string };

type Props = {
  group: Group | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
};

/** The Owner says which agent profiles may work on a group's servers: every one, or only the ticked ones. */
export function AgentRuleDialog({ group, open, onOpenChange }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        {/* Keyed by the group, and unmounted when closed, so it always starts from the group's saved rule. */}
        {group && <RuleBody key={group.id} group={group} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function RuleBody({ group, onDone }: { group: Group; onDone: () => void }) {
  const [saved, setSaved] = useState<GroupRule | null>(null);
  const [rule, setRule] = useState<GroupRule["rule"]>("all");
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    readGroupRule(group.id).then(
      (loaded) => {
        setSaved(loaded);
        setRule(loaded.rule);
        // Under `all` every profile is allowed, so every box starts ticked.
        setTicked(new Set(loaded.profiles.filter((p) => p.allowed).map((p) => p.id)));
      },
      (e: unknown) => setError(messageFor(e instanceof ApiError ? e.detail : "error")),
    );
  }, [group.id]);

  const profileIds = saved ? saved.profiles.filter((p) => ticked.has(p.id)).map((p) => p.id) : [];
  const unchanged =
    saved !== null &&
    rule === saved.rule &&
    (rule === "all" || saved.profiles.every((p) => p.allowed === ticked.has(p.id)));

  function tick(id: string, on: boolean) {
    setTicked((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await saveGroupRule(group.id, rule, profileIds);
      return onDone();
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Agent profiles of {group.name}</DialogTitle>
        <DialogDescription>
          Which agent profiles may work on this group&apos;s servers. Applies from an agent&apos;s next tool call.
        </DialogDescription>
      </DialogHeader>
      {error && <Alert variant="destructive">{error}</Alert>}
      {saved && (
        <form onSubmit={submit} noValidate className="grid gap-4">
          <RadioGroup
            aria-label="Agent profiles allowed"
            value={rule}
            onValueChange={(r) => setRule(r as GroupRule["rule"])}
          >
            <div className="flex items-center gap-2">
              <RadioGroupItem id="agent-rule-all" value="all" />
              <Label htmlFor="agent-rule-all" className="font-normal">
                Every agent profile
              </Label>
            </div>
            <div className="flex items-center gap-2">
              <RadioGroupItem id="agent-rule-listed" value="listed" />
              <Label htmlFor="agent-rule-listed" className="font-normal">
                Only these
              </Label>
            </div>
          </RadioGroup>
          {saved.profiles.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              There is no agent profile yet. Add one on the{" "}
              <Link href="/settings/agent-profiles" className="underline underline-offset-4">
                Agent profiles
              </Link>{" "}
              tab.
            </p>
          ) : (
            <div className="space-y-2 pl-6">
              {saved.profiles.map((profile) => (
                <div key={profile.id} className="flex items-start gap-2">
                  <Checkbox
                    id={`agent-rule-${profile.id}`}
                    checked={ticked.has(profile.id)}
                    disabled={rule === "all"}
                    onCheckedChange={(v) => tick(profile.id, v === true)}
                    className="mt-0.5"
                  />
                  <Label htmlFor={`agent-rule-${profile.id}`} className="flex flex-col items-start gap-0.5 font-normal">
                    {profile.name}
                    <span className="font-mono text-xs text-muted-foreground">{profile.model ?? "No model"}</span>
                  </Label>
                </div>
              ))}
            </div>
          )}
          <p className="text-sm text-muted-foreground">
            A new agent profile is not allowed in this group until it is ticked here, while the group is on Only these.
          </p>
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
