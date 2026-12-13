"use client";

import { useState, type FormEvent } from "react";
import { ServerChecklist } from "@/components/secrets/server-checklist";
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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError } from "@/lib/api";
import { messageFor } from "@/lib/auth/messages";
import {
  createSecret,
  SECRET_TYPES,
  TYPE_LABELS,
  updateSecret,
  VALUE_RULE,
  valueProblem,
  valueRefused,
  type Secret,
  type SecretPatch,
  type SecretType,
} from "@/lib/secrets";
import type { Server } from "@/lib/servers";
import { cn } from "@/lib/utils";

type Props = {
  /** The secret to edit, or null for a new one. */
  secret: Secret | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The groups whose secrets the person manages. */
  groups: { id: string; name: string }[];
  /** Whether the person may manage platform secrets (an Owner). */
  platform: boolean;
  servers: Server[];
  onSaved: () => void;
  /** The secret no longer exists, or the person no longer sees it. */
  onGone: () => void;
  /** A new secret's starting value and type, such as a finding of the chat's secret scan. */
  initial?: { value: string; type: SecretType };
  /** Told the created secret, before `onSaved`. */
  onCreated?: (secret: Secret) => void;
};

/** The Select's value for a platform secret, which has no group id. */
const PLATFORM = "platform";

/** The `Input` look, for the multi-line box the kit has no component for. */
const BOX_CLASSES = cn(
  "w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs",
  "transition-[color,box-shadow] outline-none placeholder:text-muted-foreground md:text-sm dark:bg-input/30",
  "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
  "aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40",
);

/** An optional text field: blank is null. */
function optional(text: string): string | null {
  const trimmed = text.trim();
  return trimmed === "" ? null : trimmed;
}

/**
 * The write-only value field: a multi-line box for an SSH key, a masked field otherwise. It never shows what was
 * saved, has no show button, and tells the browser not to fill or keep it.
 */
export function ValueField({
  id,
  type,
  value,
  problem,
  onChange,
}: {
  id: string;
  type: SecretType;
  value: string;
  problem: string | null;
  onChange: (value: string) => void;
}) {
  const described = problem ? `${id}-problem` : undefined;
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>Value</Label>
      {type === "ssh_key" ? (
        <textarea
          id={id}
          rows={6}
          autoComplete="off"
          spellCheck={false}
          aria-invalid={problem ? true : undefined}
          aria-describedby={described}
          className={cn(BOX_CLASSES, "font-mono")}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <Input
          id={id}
          type="password"
          autoComplete="new-password"
          aria-invalid={problem ? true : undefined}
          aria-describedby={described}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      {problem && (
        <p id={described} className="text-sm text-destructive">
          {problem}
        </p>
      )}
    </div>
  );
}

/** Creates a secret, or edits the details of `secret`; its value is never shown, and only Rotate value replaces it. */
export function SecretDialog({ secret, open, onOpenChange, ...rest }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        {/* Keyed by the secret, and unmounted when closed, so a typed value never outlives the dialog. */}
        {secret ? (
          <EditForm key={secret.id} secret={secret} onSaved={rest.onSaved} onGone={rest.onGone} />
        ) : (
          <NewForm key="new" {...rest} />
        )}
      </DialogContent>
    </Dialog>
  );
}

function NewForm({
  groups,
  platform,
  servers,
  onSaved,
  onGone,
  initial,
  onCreated,
}: Pick<Props, "groups" | "platform" | "servers" | "onSaved" | "onGone" | "initial" | "onCreated">) {
  const [name, setName] = useState("");
  const [group, setGroup] = useState(groups[0]?.id ?? PLATFORM);
  const [type, setType] = useState<SecretType>(initial?.type ?? "password");
  const [value, setValue] = useState(initial?.value ?? "");
  const [envVar, setEnvVar] = useState("");
  const [description, setDescription] = useState("");
  const [rotateBy, setRotateBy] = useState("");
  const [serverIds, setServerIds] = useState<string[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const groupId = group === PLATFORM ? null : group;

  function chooseGroup(next: string) {
    setGroup(next);
    setServerIds([]);
  }

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    const found = valueProblem(value);
    setProblem(found);
    if (found) return;
    setBusy(true);
    try {
      const created = await createSecret({
        name: name.trim(),
        group_id: groupId,
        type,
        description: optional(description),
        env_var: optional(envVar),
        rotate_by: rotateBy || null,
        value,
        server_ids: serverIds,
      });
      onCreated?.(created);
      onSaved();
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) onGone();
      else if (valueRefused(e)) setProblem(VALUE_RULE);
      else setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>New secret</DialogTitle>
        <DialogDescription>Agents use it by name. Its value cannot be read back, only replaced.</DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4" noValidate>
        {error && <Alert variant="destructive">{error}</Alert>}
        <div className="space-y-2">
          <Label htmlFor="secret-name">Name</Label>
          <Input
            id="secret-name"
            required
            maxLength={64}
            autoComplete="off"
            aria-describedby="secret-name-hint"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <p id="secret-name-hint" className="text-sm text-muted-foreground">
            Letters, digits, dot, dash and underscore, up to 64.
          </p>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2">
            <Label htmlFor="secret-group">Group</Label>
            <Select value={group} onValueChange={chooseGroup}>
              <SelectTrigger id="secret-group" aria-label="Group" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {groups.map((g) => (
                  <SelectItem key={g.id} value={g.id}>
                    {g.name}
                  </SelectItem>
                ))}
                {platform && <SelectItem value={PLATFORM}>Platform (no group)</SelectItem>}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="secret-type">Type</Label>
            <Select value={type} onValueChange={(t) => setType(t as SecretType)}>
              <SelectTrigger id="secret-type" aria-label="Type" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {SECRET_TYPES.map((t) => (
                  <SelectItem key={t} value={t}>
                    {TYPE_LABELS[t]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
        <ValueField id="secret-value" type={type} value={value} problem={problem} onChange={setValue} />
        <DetailFields
          envVar={envVar}
          description={description}
          rotateBy={rotateBy}
          onEnvVar={setEnvVar}
          onDescription={setDescription}
          onRotateBy={setRotateBy}
        />
        <div role="group" aria-labelledby="secret-servers" className="space-y-2">
          <p id="secret-servers" className="text-sm font-medium">
            Allowed on
          </p>
          <ServerChecklist servers={servers} groupId={groupId} selected={serverIds} onChange={setServerIds} />
        </div>
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="outline">
              Cancel
            </Button>
          </DialogClose>
          <Button type="submit" disabled={busy}>
            Create secret
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}

function EditForm({ secret, onSaved, onGone }: { secret: Secret; onSaved: () => void; onGone: () => void }) {
  const [envVar, setEnvVar] = useState(secret.env_var ?? "");
  const [description, setDescription] = useState(secret.description ?? "");
  const [rotateBy, setRotateBy] = useState(secret.rotate_by ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    const fields: SecretPatch = {
      env_var: optional(envVar),
      description: optional(description),
      rotate_by: rotateBy || null,
    };
    const patch = Object.fromEntries(
      Object.entries(fields).filter(([key, v]) => secret[key as keyof SecretPatch] !== v),
    ) as SecretPatch;
    if (Object.keys(patch).length === 0) {
      setError(messageFor("no_change"));
      return;
    }
    setBusy(true);
    try {
      await updateSecret(secret.id, patch);
      onSaved();
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) onGone();
      else setError(messageFor(e instanceof ApiError ? e.detail : "error"));
    }
    setBusy(false);
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Edit {secret.name}</DialogTitle>
        <DialogDescription>
          Its name, group and type stay as they are. Rotate value replaces the value.
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="grid gap-4" noValidate>
        {error && <Alert variant="destructive">{error}</Alert>}
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-muted-foreground">Name</dt>
          <dd className="font-mono">{secret.name}</dd>
          <dt className="text-muted-foreground">Group</dt>
          <dd>{secret.group_name ?? "Platform"}</dd>
          <dt className="text-muted-foreground">Type</dt>
          <dd>{TYPE_LABELS[secret.type]}</dd>
        </dl>
        <DetailFields
          envVar={envVar}
          description={description}
          rotateBy={rotateBy}
          onEnvVar={setEnvVar}
          onDescription={setDescription}
          onRotateBy={setRotateBy}
        />
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="outline">
              Cancel
            </Button>
          </DialogClose>
          <Button type="submit" disabled={busy}>
            Save
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}

/** The details both forms edit: the environment variable, the description and the rotation date. */
function DetailFields(props: {
  envVar: string;
  description: string;
  rotateBy: string;
  onEnvVar: (v: string) => void;
  onDescription: (v: string) => void;
  onRotateBy: (v: string) => void;
}) {
  return (
    <>
      <div className="space-y-2">
        <Label htmlFor="secret-env-var">Environment variable</Label>
        <Input
          id="secret-env-var"
          autoComplete="off"
          spellCheck={false}
          className="font-mono"
          value={props.envVar}
          onChange={(e) => props.onEnvVar(e.target.value)}
        />
      </div>
      <div className="space-y-2">
        <Label htmlFor="secret-description">Description</Label>
        <Input
          id="secret-description"
          value={props.description}
          onChange={(e) => props.onDescription(e.target.value)}
        />
      </div>
      <div className="space-y-2">
        <Label htmlFor="secret-rotate-by">Rotate by</Label>
        <Input
          id="secret-rotate-by"
          type="date"
          className="w-fit"
          value={props.rotateBy}
          onChange={(e) => props.onRotateBy(e.target.value)}
        />
      </div>
    </>
  );
}
