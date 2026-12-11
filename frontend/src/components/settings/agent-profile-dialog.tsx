"use client";

import { useState, type FormEvent } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { type AgentProfile, DEFAULT_LIMITS } from "@/lib/agent-profiles";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { cn } from "@/lib/utils";

type Props = {
  /** The profile to edit, or null for a new one. */
  profile: AgentProfile | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
};

type LimitKey = keyof typeof DEFAULT_LIMITS;

/** Each limit's field: its label, the "No limit" checkbox's label and the backend's bounds. */
const LIMITS: { key: LimitKey; label: string; none: string; max: number }[] = [
  { key: "timeout_seconds", label: "Time limit (seconds)", none: "No time limit", max: 86400 },
  { key: "max_commands", label: "Commands", none: "No command limit", max: 1000 },
  { key: "token_budget", label: "Tokens", none: "No token limit", max: 10_000_000_000 },
];

/** Sets up how an agent is run: its model, API base, provider key, system instructions and limits. */
export function AgentProfileDialog({ profile, open, onOpenChange, onSaved }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        {/* Unmounted when closed, so the form always starts from the saved profile. */}
        {open && <AgentProfileForm key={profile?.id ?? "new"} profile={profile} onSaved={onSaved} />}
      </DialogContent>
    </Dialog>
  );
}

function AgentProfileForm({ profile, onSaved }: { profile: AgentProfile | null; onSaved: () => void }) {
  const [name, setName] = useState(profile?.name ?? "");
  const [model, setModel] = useState(profile?.model ?? "");
  const [apiBase, setApiBase] = useState(profile?.api_base ?? "");
  // The saved key is never shown: the field holds only what is typed.
  const [key, setKey] = useState("");
  const [removeKey, setRemoveKey] = useState(false);
  const [instructions, setInstructions] = useState(profile?.system_instructions ?? "");
  // An empty limit is NaN in its field; "No limit" sends null.
  const [limits, setLimits] = useState<Record<LimitKey, number | null>>(() => {
    if (!profile) return DEFAULT_LIMITS;
    const { timeout_seconds, max_commands, token_budget } = profile;
    return { timeout_seconds, max_commands, token_budget };
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const keySet = profile?.key_set ?? false;

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const body = {
      name,
      model,
      api_base: apiBase,
      system_instructions: instructions,
      ...limits,
      // Without a key the saved one stays, "" removes it.
      ...(removeKey ? { api_key: "" } : key ? { api_key: key } : {}),
    };
    try {
      if (profile) {
        await apiFetch<AgentProfile>(`/agent-profiles/${profile.id}`, { method: "PUT", body });
      } else {
        await apiFetch<AgentProfile>("/agent-profiles", { method: "POST", body });
      }
      onSaved();
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{profile ? `Edit ${profile.name}` : "New agent profile"}</DialogTitle>
        <DialogDescription>
          How an agent is run: LiteLLM calls the model with the gateway&apos;s tools.
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        <div className="space-y-2">
          <Label htmlFor="agent-profile-name">Name</Label>
          <Input
            id="agent-profile-name"
            required
            maxLength={100}
            autoComplete="off"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="agent-profile-model">Model</Label>
          <Input
            id="agent-profile-model"
            className="font-mono"
            required
            maxLength={200}
            autoComplete="off"
            placeholder="openrouter/anthropic/claude-sonnet-4.5"
            aria-describedby="agent-profile-model-hint"
            value={model}
            onChange={(e) => setModel(e.target.value)}
          />
          <p id="agent-profile-model-hint" className="text-sm text-muted-foreground">
            LiteLLM&apos;s name: the provider, then the model.
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="agent-profile-api-base">API base (optional)</Label>
          <Input
            id="agent-profile-api-base"
            type="url"
            className="font-mono"
            maxLength={2048}
            autoComplete="off"
            placeholder="Provider's own"
            value={apiBase}
            onChange={(e) => setApiBase(e.target.value)}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="agent-profile-key">Provider key</Label>
          <Input
            id="agent-profile-key"
            type="password"
            autoComplete="new-password"
            maxLength={4096}
            placeholder={keySet ? "Saved, type to replace" : undefined}
            aria-describedby="agent-profile-key-hint"
            disabled={removeKey}
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
          <p id="agent-profile-key-hint" className="text-sm text-muted-foreground">
            It is never shown again once saved.
          </p>
          {keySet && (
            <div className="flex items-center gap-2">
              <Checkbox
                id="agent-profile-remove-key"
                checked={removeKey}
                onCheckedChange={(checked) => {
                  setRemoveKey(checked === true);
                  setKey("");
                }}
              />
              <Label htmlFor="agent-profile-remove-key" className="font-normal">
                Remove the saved key
              </Label>
            </div>
          )}
        </div>
        <div className="space-y-2">
          <Label htmlFor="agent-profile-instructions">System instructions</Label>
          <textarea
            id="agent-profile-instructions"
            rows={5}
            maxLength={20000}
            className={cn(
              "w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs transition-[color,box-shadow] outline-none placeholder:text-muted-foreground md:text-sm dark:bg-input/30",
              "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
            )}
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
          />
        </div>
        <fieldset className="grid gap-3">
          <legend className="mb-2 text-sm font-medium">Limits of a session</legend>
          {LIMITS.map(({ key: limit, label, none, max }) => {
            const value = limits[limit];
            return (
              <div key={limit} className="flex flex-wrap items-center gap-3">
                <Label htmlFor={`agent-profile-${limit}`} className="w-40">
                  {label}
                </Label>
                <Input
                  id={`agent-profile-${limit}`}
                  type="number"
                  required={value !== null}
                  min={1}
                  max={max}
                  step={1}
                  className="w-40"
                  disabled={value === null}
                  value={value === null || Number.isNaN(value) ? "" : value}
                  onChange={(e) => setLimits((l) => ({ ...l, [limit]: e.target.valueAsNumber }))}
                />
                <div className="flex items-center gap-2">
                  <Checkbox
                    id={`agent-profile-${limit}-none`}
                    aria-label={none}
                    checked={value === null}
                    onCheckedChange={(checked) =>
                      setLimits((l) => ({ ...l, [limit]: checked === true ? null : DEFAULT_LIMITS[limit] }))
                    }
                  />
                  <Label htmlFor={`agent-profile-${limit}-none`} className="font-normal">
                    No limit
                  </Label>
                </div>
              </div>
            );
          })}
        </fieldset>
        <DialogFooter>
          <Button type="submit" disabled={busy}>
            Save
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
