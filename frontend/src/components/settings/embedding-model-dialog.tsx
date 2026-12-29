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
import type { EmbeddingModelSettings } from "@/lib/embedding-model";

type Props = {
  settings: EmbeddingModelSettings | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
};

/** Sets up the embedding model search by meaning needs: its name, an optional API base and the model key. */
export function EmbeddingModelDialog({ settings, open, onOpenChange, onSaved }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        {/* Unmounted when closed, so the form always starts from the saved settings. */}
        {settings && <EmbeddingModelForm settings={settings} onSaved={onSaved} />}
      </DialogContent>
    </Dialog>
  );
}

function EmbeddingModelForm({ settings, onSaved }: { settings: EmbeddingModelSettings; onSaved: () => void }) {
  const [enabled, setEnabled] = useState(settings.enabled);
  const [model, setModel] = useState(settings.model ?? "");
  const [apiBase, setApiBase] = useState(settings.api_base ?? "");
  // The saved key is never shown: the field holds only what is typed.
  const [key, setKey] = useState("");
  const [removeKey, setRemoveKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inClear = apiBase.trim().toLowerCase().startsWith("http://");
  // Compared as the backend saves them: without outer spaces, and an empty API base as none.
  const anotherModel =
    settings.model !== null && (model.trim() !== settings.model || apiBase.trim() !== (settings.api_base ?? ""));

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
      await apiFetch<EmbeddingModelSettings>("/embedding-model", { method: "PUT", body });
      onSaved();
    } catch (e) {
      setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Embedding model</DialogTitle>
        <DialogDescription>
          Search by meaning compares the numbers this model gives for each text. Without it, agents search by words
          alone.
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4">
        {error && <Alert variant="destructive">{error}</Alert>}
        <div className="flex items-center gap-2">
          <Switch id="embedding-enabled" checked={enabled} onCheckedChange={setEnabled} />
          <Label htmlFor="embedding-enabled">Search by meaning</Label>
        </div>
        <div className="space-y-2">
          <Label htmlFor="embedding-model">Model</Label>
          <Input
            id="embedding-model"
            className="font-mono"
            required
            maxLength={200}
            autoComplete="off"
            aria-describedby="embedding-model-hint"
            value={model}
            onChange={(e) => setModel(e.target.value)}
          />
          <p id="embedding-model-hint" className="text-sm text-muted-foreground">
            LiteLLM&apos;s name: the provider, then the model.
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="embedding-api-base">API base (optional)</Label>
          <Input
            id="embedding-api-base"
            type="url"
            className="font-mono"
            maxLength={2048}
            autoComplete="off"
            aria-describedby={inClear ? "embedding-api-base-hint" : undefined}
            value={apiBase}
            onChange={(e) => setApiBase(e.target.value)}
          />
          {inClear && (
            <p id="embedding-api-base-hint" className="text-sm text-amber-ink">
              The model key then travels in clear.
            </p>
          )}
        </div>
        <div className="space-y-2">
          <Label htmlFor="embedding-key">Model key</Label>
          <Input
            id="embedding-key"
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
                id="embedding-remove-key"
                checked={removeKey}
                onCheckedChange={(checked) => {
                  setRemoveKey(checked === true);
                  setKey("");
                }}
              />
              <Label htmlFor="embedding-remove-key" className="font-normal">
                Remove the saved key
              </Label>
            </div>
          )}
        </div>
        <div>
          <p aria-live="polite" className="text-sm text-amber-ink not-empty:mb-4">
            {anotherModel &&
              "Every entry is prepared again for the new model. Until then, search by meaning finds only the entries " +
                "that are ready."}
          </p>
          <DialogFooter>
            <Button type="submit" disabled={busy}>
              Save
            </Button>
          </DialogFooter>
        </div>
      </form>
    </>
  );
}
