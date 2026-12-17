"use client";

import { TriangleAlertIcon } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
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
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  API_FAMILY_TEXT,
  type AcpAgents,
  type AgentProfile,
  DEFAULT_LIMITS,
  readAcpAgents,
} from "@/lib/agent-profiles";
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

type Backend = "litellm" | "acp";

const LITELLM_MODEL_EXAMPLE = "openrouter/anthropic/claude-sonnet-4.5";
/** An example of the provider's own model name for each ACP agent; the others go through OpenRouter. */
const ACP_MODEL_EXAMPLE: Record<string, string> = { "claude-code": "claude-sonnet-4-5", codex: "gpt-5" };

/**
 * Sets up how an agent is run: LiteLLM or an ACP agent, its model, API base, provider key, system instructions and
 * limits.
 */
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
  const [backend, setBackend] = useState<Backend>(profile?.backend === "acp" ? "acp" : "litellm");
  const [agentName, setAgentName] = useState(profile?.agent ?? null);
  const [acp, setAcp] = useState<AcpAgents | null>(null);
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
  const isAcp = backend === "acp";
  // Until one is picked, a new ACP profile runs the first agent of the list.
  const agent = acp?.agents.find((a) => a.name === agentName) ?? (agentName ? null : (acp?.agents[0] ?? null));

  useEffect(() => {
    readAcpAgents().then(setAcp, (e) => setError(messageFor(e instanceof ApiError ? e.detail : "error")));
  }, []);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const body = {
      name,
      backend,
      agent: isAcp ? (agent?.name ?? agentName) : null,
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
        <DialogDescription>How an agent is run: its model, its provider key and its limits.</DialogDescription>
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
          <Label id="agent-profile-backend">Runs with</Label>
          <RadioGroup
            aria-labelledby="agent-profile-backend"
            value={backend}
            disabled={profile !== null}
            onValueChange={(b) => setBackend(b as Backend)}
          >
            <div className="flex items-start gap-2">
              <RadioGroupItem
                id="agent-profile-litellm"
                value="litellm"
                className="mt-0.5"
                aria-describedby="agent-profile-litellm-hint"
              />
              <div className="grid gap-1">
                <Label htmlFor="agent-profile-litellm" className="font-normal">
                  LiteLLM agent
                </Label>
                <p id="agent-profile-litellm-hint" className="text-sm text-muted-foreground">
                  LiteLLM calls the model with the gateway&apos;s tools.
                </p>
              </div>
            </div>
            <div className="flex items-start gap-2">
              <RadioGroupItem
                id="agent-profile-acp"
                value="acp"
                className="mt-0.5"
                aria-describedby="agent-profile-acp-hint"
              />
              <div className="grid gap-1">
                <Label htmlFor="agent-profile-acp" className="font-normal">
                  ACP agent
                </Label>
                <p id="agent-profile-acp-hint" className="text-sm text-muted-foreground">
                  An agent product runs in a sandbox and reaches the gateway&apos;s tools over MCP.
                </p>
              </div>
            </div>
          </RadioGroup>
        </div>
        {isAcp && acp && !acp.sandboxes && (
          <Alert className="border-amber text-amber-ink">
            <TriangleAlertIcon aria-hidden />
            <AlertDescription className="text-amber-ink">
              Sandboxes are off on this instance: a session with this profile fails until .env has SANDBOXES=on. You can
              still save it.
            </AlertDescription>
          </Alert>
        )}
        {isAcp && (
          <div className="space-y-2">
            <Label htmlFor="agent-profile-agent">Agent</Label>
            <Select value={agent?.name ?? ""} onValueChange={setAgentName}>
              <SelectTrigger
                id="agent-profile-agent"
                aria-label="Agent"
                aria-describedby="agent-profile-agent-hint"
                className="w-full"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {acp?.agents.map((a) => (
                  <SelectItem key={a.name} value={a.name}>
                    {a.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {agent && (
              <p id="agent-profile-agent-hint" className="text-sm text-muted-foreground">
                {`Speaks ${API_FAMILY_TEXT[agent.api_family] ?? agent.api_family} · pinned ${agent.version}`}
              </p>
            )}
          </div>
        )}
        <div className="space-y-2">
          <Label htmlFor="agent-profile-model">Model</Label>
          <Input
            id="agent-profile-model"
            className="font-mono"
            required
            maxLength={200}
            autoComplete="off"
            placeholder={isAcp ? (ACP_MODEL_EXAMPLE[agent?.name ?? ""] ?? "openai/gpt-5") : LITELLM_MODEL_EXAMPLE}
            aria-describedby="agent-profile-model-hint"
            value={model}
            onChange={(e) => setModel(e.target.value)}
          />
          <p id="agent-profile-model-hint" className="text-sm text-muted-foreground">
            {isAcp ? "The provider's own model name." : "LiteLLM's name: the provider, then the model."}
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="agent-profile-api-base">{isAcp ? "API base" : "API base (optional)"}</Label>
          <Input
            id="agent-profile-api-base"
            type="url"
            className="font-mono"
            required={isAcp}
            maxLength={2048}
            autoComplete="off"
            placeholder={isAcp ? agent?.api_base_example : "Provider's own"}
            aria-describedby={isAcp ? "agent-profile-api-base-hint" : undefined}
            value={apiBase}
            onChange={(e) => setApiBase(e.target.value)}
          />
          {isAcp && (
            <p id="agent-profile-api-base-hint" className="text-sm text-muted-foreground">
              The relay adds the agent&apos;s own path to this address.
            </p>
          )}
        </div>
        <div className="space-y-2">
          <Label htmlFor="agent-profile-key">Provider key</Label>
          <Input
            id="agent-profile-key"
            type="password"
            autoComplete="new-password"
            maxLength={4096}
            required={isAcp && !keySet}
            placeholder={keySet ? "Saved, type to replace" : undefined}
            aria-describedby="agent-profile-key-hint"
            disabled={removeKey}
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
          <p id="agent-profile-key-hint" className="text-sm text-muted-foreground">
            It is never shown again once saved.
          </p>
          {keySet && !isAcp && (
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
        {isAcp && (
          <div className="space-y-1 text-sm text-muted-foreground">
            <p>The platform counts this profile&apos;s limits: the gateway its commands, the model relay its tokens.</p>
            <p>
              The agent&apos;s own tools stay on, its web search included: a search runs at the provider, outside the
              sandbox.
            </p>
          </div>
        )}
        <DialogFooter>
          <Button type="submit" disabled={busy}>
            Save
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
