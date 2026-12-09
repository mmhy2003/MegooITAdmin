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
import { Switch } from "@/components/ui/switch";
import { ApiError, apiFetch } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import { DEFAULT_MODEL, type DecisionModelSettings } from "@/lib/decision-model";

type Props = {
  settings: DecisionModelSettings | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
};

/** Sets up the decision model the gateway may ask: its name, an optional API base and the model key. */
export function DecisionModelDialog({ settings, open, onOpenChange, onSaved }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        {/* Unmounted when closed, so the form always starts from the saved settings. */}
        {settings && <DecisionModelForm settings={settings} onSaved={onSaved} />}
      </DialogContent>
    </Dialog>
  );
}

function DecisionModelForm({ settings, onSaved }: { settings: DecisionModelSettings; onSaved: () => void }) {
  const [enabled, setEnabled] = useState(settings.enabled);
  const [model, setModel] = useState(settings.model ?? DEFAULT_MODEL);
  const [apiBase, setApiBase] = useState(settings.api_base ?? "");
  // The saved key is never shown: the field holds only what is typed.
  const [key, setKey] = useState("");
  const [removeKey, setRemoveKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inClear = apiBase.trim().toLowerCase().startsWith("http://");

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const body = {
      enabled,
      model,
      api_base: apiBase,
      // Without a key the saved one stays, "" removes it.
      ...(removeKey ? { api_key: "" } : key ? { api_key: key } : {}),
    };
    try {
      await apiFetch<DecisionModelSettings>("/decision-model", { method: "PUT", body });
      onSaved();
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Decision model</DialogTitle>
        <DialogDescription>
          The gateway asks this model for the risk class of a command. When it is silent, the rules decide alone.
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        <div className="flex items-center gap-2">
          <Switch id="decision-enabled" checked={enabled} onCheckedChange={setEnabled} />
          <Label htmlFor="decision-enabled">Ask the decision model</Label>
        </div>
        <div className="space-y-2">
          <Label htmlFor="decision-model">Model</Label>
          <Input
            id="decision-model"
            className="font-mono"
            required
            maxLength={200}
            autoComplete="off"
            aria-describedby="decision-model-hint"
            value={model}
            onChange={(e) => setModel(e.target.value)}
          />
          <p id="decision-model-hint" className="text-sm text-muted-foreground">
            LiteLLM&apos;s name: the provider, then the model.
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="decision-api-base">API base (optional)</Label>
          <Input
            id="decision-api-base"
            type="url"
            className="font-mono"
            maxLength={2048}
            autoComplete="off"
            aria-describedby={inClear ? "decision-api-base-hint" : undefined}
            value={apiBase}
            onChange={(e) => setApiBase(e.target.value)}
          />
          {inClear && (
            <p id="decision-api-base-hint" className="text-sm text-amber-ink">
              The model key then travels in clear.
            </p>
          )}
        </div>
        <div className="space-y-2">
          <Label htmlFor="decision-key">Model key</Label>
          <Input
            id="decision-key"
            type="password"
            autoComplete="new-password"
            maxLength={4096}
            placeholder={settings.key_set ? "Saved, type to replace" : undefined}
            disabled={removeKey}
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
          {settings.key_set && (
            <div className="flex items-center gap-2">
              <Checkbox
                id="decision-remove-key"
                checked={removeKey}
                onCheckedChange={(checked) => {
                  setRemoveKey(checked === true);
                  setKey("");
                }}
              />
              <Label htmlFor="decision-remove-key" className="font-normal">
                Remove the saved key
              </Label>
            </div>
          )}
        </div>
        <DialogFooter>
          <Button type="submit" disabled={busy}>
            Save
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
