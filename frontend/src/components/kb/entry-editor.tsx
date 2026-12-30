"use client";

import { FileTerminal } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { EntryBody } from "@/components/kb/entry-body";
import type { Me } from "@/components/profile/profile-page";
import { ChipInput } from "@/components/servers/tag-input";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import type { ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import type { Finding } from "@/lib/assistant/api";
import { FINDING_LABELS, maskedPreview, replaceFinding } from "@/lib/assistant/findings";
import { messageFor } from "@/lib/auth/messages";
import {
  changeEntry,
  createEntry,
  type EntryType,
  getEntry,
  isSecretLike,
  type KbEntryDetail,
  type SecretLikeRefusal,
} from "@/lib/kb/api";
import { wrapEvidence } from "@/lib/kb/evidence";
import { readyToPromote, TYPE_LABELS } from "@/lib/kb/format";
import { addTag, type Server } from "@/lib/servers";
import { cn } from "@/lib/utils";

/** A person writes these types; interaction summaries are written by the platform only. */
const WRITABLE_TYPES: EntryType[] = ["server_profile", "resolution", "runbook"];
/** A Select item cannot hold "", so the platform has its own value. */
const PLATFORM = "platform";
const MAX_KB_TAGS = 10;
const MAX_SERVERS = 50;
const MASK = "[SECRET-LIKE]";

const BOX_CLASSES = cn(
  "min-h-96 w-full min-w-0 resize-y rounded-md border border-input bg-transparent px-3 py-2 font-mono text-sm",
  "shadow-xs transition-[color,box-shadow] outline-none dark:bg-input/30",
  "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
);

const MESSAGES: Record<string, string> = {
  secret_in_tags: "A tag looks like a secret.",
  evidence_unclosed: "A server output block is never closed.",
  too_long: "With the markers written in, the title or the text is too long. Shorten it, then save again.",
  redaction_unavailable: "The vault could not check this text. Nothing was saved; try again.",
  already_promoted: "This resolution already has a runbook.",
  not_ready_to_promote: "This resolution has not worked twice yet.",
  not_a_resolution: "Only a resolution can be promoted.",
};

/** `entry` is the one being changed, and `source` the resolution a new runbook is made from. */
type Context = {
  me: Me;
  groups: ServerGroup[];
  servers: Server[];
  entry: KbEntryDetail | null;
  source: KbEntryDetail | null;
};
type Place = SecretLikeRefusal["findings"][number];
/** Why the last save was refused; the conflict and the existing profile carry a link. */
type Refusal =
  | { kind: "message"; text: string }
  | { kind: "secret_like"; count: number }
  | { kind: "conflict" }
  | { kind: "profile_exists"; entryId: string };

function profileOf(e: unknown): string | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  const detail = e.body.detail as { reason?: unknown; entry_id?: unknown } | null;
  return detail?.reason === "profile_exists" && typeof detail.entry_id === "string" ? detail.entry_id : null;
}

function refusalOf(e: unknown): Refusal {
  const profile = profileOf(e);
  if (profile !== null) return { kind: "profile_exists", entryId: profile };
  if (!(e instanceof ApiError)) return { kind: "message", text: "Something went wrong. Try again." };
  if (e.detail === "version_conflict") return { kind: "conflict" };
  return { kind: "message", text: MESSAGES[e.detail] ?? e.detail };
}

/** Why no runbook can be made from this entry, in the order the API checks; null when one can. */
function notReady(source: KbEntryDetail): string | null {
  if (readyToPromote(source)) return null;
  if (!source.can_manage) return messageFor("forbidden");
  if (source.type !== "resolution") return MESSAGES.not_a_resolution;
  return source.promoted_to === null ? MESSAGES.not_ready_to_promote : MESSAGES.already_promoted;
}

/** The text with every place of one field replaced by the marker, from the last to the first. */
function masked(text: string, places: Place[]): string {
  let findings: Finding[] = [...places].sort((a, b) => a.start - b.start);
  let out = text;
  while (findings.length > 0) {
    ({ text: out, findings } = replaceFinding(out, findings, findings.length - 1, MASK));
  }
  return out;
}

function Field({ id, label, children }: { id: string; label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>{label}</Label>
      {children}
    </div>
  );
}

/**
 * The editor of an entry: without `entryId` it creates one, with it it changes the entry from its current version.
 * With `promoteFrom` it creates a runbook, filled from that resolution, which stays as it is.
 * A save refused as secret-like takes the redacted texts, lists the places and offers Mask them.
 */
export function EntryEditor({ entryId, promoteFrom }: { entryId?: string; promoteFrom?: string }) {
  const router = useRouter();
  const [context, setContext] = useState<Context | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [type, setType] = useState<EntryType>("resolution");
  const [group, setGroup] = useState<string>("");
  const [serverNames, setServerNames] = useState<string[]>([]);
  const [tags, setTags] = useState<string[]>([]);
  const [body, setBody] = useState("");
  const [labelling, setLabelling] = useState(false);
  const [label, setLabel] = useState("");
  const [places, setPlaces] = useState<Place[]>([]);
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [saving, setSaving] = useState(false);
  const textRef = useRef<HTMLTextAreaElement>(null);
  // The selection when Insert server output was pressed: the label's input takes the focus.
  const selection = useRef({ start: 0, end: 0 });

  useEffect(() => {
    const filledFrom = entryId ?? promoteFrom;
    Promise.all([
      apiFetch<Me>("/auth/me"),
      apiFetch<ServerGroup[]>("/server-groups"),
      apiFetch<Server[]>("/servers"),
      filledFrom === undefined ? Promise.resolve(null) : getEntry(filledFrom),
    ]).then(
      ([me, groups, servers, filled]) => {
        const promoting = entryId === undefined;
        setContext({ me, groups, servers, entry: promoting ? null : filled, source: promoting ? filled : null });
        if (filled !== null) {
          setTitle(filled.title);
          setType(promoting ? "runbook" : filled.type);
          setGroup(filled.group_id ?? PLATFORM);
          setServerNames(filled.servers.filter((s) => s.id !== null).map((s) => s.name));
          setTags(filled.tags);
          setBody(filled.body);
        } else {
          const managed = groups.find((g) => g.can_manage);
          setGroup(managed?.id ?? PLATFORM);
        }
      },
      (e: unknown) => {
        if (e instanceof ApiError && e.status === 404) setLoadError("This entry does not exist, or you cannot see it.");
        else setLoadError("Something went wrong. Try again.");
      },
    );
  }, [entryId, promoteFrom]);

  if (loadError !== null) return <Alert variant="destructive">{loadError}</Alert>;
  if (context === null) return <Skeleton className="h-96 w-full" />;

  const { source } = context;
  const refused = source && notReady(source);
  if (source && refused) {
    return (
      <Card>
        <CardContent className="space-y-4">
          <p>{refused}</p>
          <Button variant="outline" asChild>
            <Link href={`/knowledge-base/${source.id}`}>Back to the entry</Link>
          </Button>
        </CardContent>
      </Card>
    );
  }

  const creating = context.entry === null;
  const owner = context.me.user.platform_role === "owner";
  const groupChoices = context.groups.filter((g) => g.can_manage);
  const groupServers = context.servers.filter((s) => s.group_id === group);
  const filled = context.entry ?? source;
  const cancelHref = filled ? `/knowledge-base/${filled.id}` : "/knowledge-base";

  function idsOf(names: string[]): string[] {
    const known = new Map<string, string>();
    for (const s of filled?.servers ?? []) if (s.id !== null) known.set(s.name, s.id);
    for (const s of groupServers) known.set(s.name, s.id);
    return names.flatMap((name) => known.get(name) ?? []);
  }

  function addServer(values: string[], raw: string): string[] | string {
    const name = raw.trim();
    if (name === "" || values.includes(name)) return values;
    if (!groupServers.some((s) => s.name === name)) return `No server named ${name} in this group.`;
    return [...values, name];
  }

  function chooseGroup(id: string) {
    setGroup(id);
    setServerNames([]);
  }

  function editTitle(value: string) {
    setTitle(value);
    setPlaces([]);
  }

  function editBody(value: string) {
    setBody(value);
    setPlaces([]);
  }

  function startLabel() {
    const box = textRef.current;
    selection.current = { start: box?.selectionStart ?? body.length, end: box?.selectionEnd ?? body.length };
    setLabel("");
    setLabelling(true);
  }

  function insertEvidence() {
    const { start, end } = selection.current;
    editBody(body.slice(0, start) + wrapEvidence(body.slice(start, end), label.trim()) + body.slice(end));
    setLabelling(false);
  }

  function maskThem() {
    setTitle(masked(title, places.filter((p) => p.field === "title")));
    setBody(masked(body, places.filter((p) => p.field === "body")));
    setPlaces([]);
    setRefusal(null);
  }

  async function save() {
    setSaving(true);
    setRefusal(null);
    const draft = {
      title,
      body,
      tags,
      server_ids: group === PLATFORM ? [] : idsOf(serverNames),
    };
    try {
      const answer = context?.entry
        ? await changeEntry(context.entry.id, { ...draft, base_version: context.entry.current_version })
        : await createEntry({
            group_id: group === PLATFORM ? null : group,
            type,
            ...draft,
            ...(source && { promoted_from: source.id }),
          });
      // The entry's page says what the save wrote: this editor is gone once it opens.
      const notice = new URLSearchParams({ saved: String(answer.current_version) });
      for (const name of answer.markers) notice.append("marker", name);
      router.push(`/knowledge-base/${answer.id}?${notice}`);
    } catch (e) {
      if (isSecretLike(e)) {
        const detail = e.body.detail;
        setTitle(detail.title);
        setBody(detail.body);
        setPlaces(detail.findings);
        setRefusal({ kind: "secret_like", count: detail.findings.length });
      } else {
        setRefusal(refusalOf(e));
      }
    }
    setSaving(false);
  }

  return (
    <Card>
      <CardContent className="space-y-6">
        <h2 className="text-xl font-semibold tracking-tight">{creating ? "New entry" : "Edit entry"}</h2>
        {source && (
          <p className="text-sm text-muted-foreground">
            A new runbook from the resolution{" "}
            <Link href={`/knowledge-base/${source.id}`} className="text-cyan-ink underline underline-offset-4">
              {source.title}
            </Link>
            . The resolution stays as it is.
          </p>
        )}
        {refusal && (
          <Alert variant="destructive">
            {refusal.kind === "message" && refusal.text}
            {refusal.kind === "secret_like" &&
              (refusal.count === 1
                ? "Not saved: 1 place looks like a secret. Rewrite it, or mask it."
                : `Not saved: ${refusal.count} places look like secrets. Rewrite them, or mask them.`)}
            {refusal.kind === "conflict" && (
              <p>
                This entry changed while you edited it.{" "}
                <Link href={cancelHref} target="_blank" className="underline underline-offset-4">
                  Open the current version
                </Link>
              </p>
            )}
            {refusal.kind === "profile_exists" && (
              <p>
                This server already has a profile.{" "}
                <Link href={`/knowledge-base/${refusal.entryId}`} className="underline underline-offset-4">
                  Open it
                </Link>
              </p>
            )}
          </Alert>
        )}
        <div className="grid gap-4 md:grid-cols-2">
          <Field id="entry-title" label="Title">
            <Input id="entry-title" value={title} maxLength={200} onChange={(e) => editTitle(e.target.value)} />
          </Field>
          {creating && (
            <div className="space-y-2">
              <Label>Type</Label>
              <Select value={type} disabled={source !== null} onValueChange={(t) => setType(t as EntryType)}>
                <SelectTrigger aria-label="Type" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {WRITABLE_TYPES.map((t) => (
                    <SelectItem key={t} value={t}>
                      {TYPE_LABELS[t]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
          {creating && (
            <div className="space-y-2">
              <Label>Group</Label>
              <Select value={group} onValueChange={chooseGroup}>
                <SelectTrigger aria-label="Group" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {groupChoices.map((g) => (
                    <SelectItem key={g.id} value={g.id}>
                      {g.name}
                    </SelectItem>
                  ))}
                  {owner && <SelectItem value={PLATFORM}>Platform</SelectItem>}
                </SelectContent>
              </Select>
            </div>
          )}
          {group !== PLATFORM && (
            <Field id="entry-servers" label="Linked servers">
              <ChipInput
                id="entry-servers"
                value={serverNames}
                onChange={setServerNames}
                add={addServer}
                max={type === "server_profile" ? 1 : MAX_SERVERS}
                placeholder="Type a server's name, then Enter"
                noun="server"
                suggestions={groupServers.map((s) => s.name)}
              />
            </Field>
          )}
          <Field id="entry-tags" label="Tags">
            <ChipInput
              id="entry-tags"
              value={tags}
              onChange={setTags}
              add={addTag}
              max={MAX_KB_TAGS}
              placeholder="Type a tag, then Enter"
              noun="tag"
            />
          </Field>
        </div>
        <div className="grid gap-6 lg:grid-cols-2">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label htmlFor="entry-text">Text</Label>
              <Button type="button" variant="outline" size="sm" onClick={startLabel}>
                <FileTerminal aria-hidden />
                Insert server output
              </Button>
            </div>
            {labelling && (
              <div className="flex gap-2">
                <Input
                  aria-label="Label"
                  placeholder="Server and command, such as web-01: nginx -t"
                  value={label}
                  autoFocus
                  onChange={(e) => setLabel(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key !== "Enter") return;
                    e.preventDefault();
                    insertEvidence();
                  }}
                />
                <Button type="button" onClick={insertEvidence}>
                  Insert
                </Button>
                <Button type="button" variant="ghost" onClick={() => setLabelling(false)}>
                  Close
                </Button>
              </div>
            )}
            <textarea
              id="entry-text"
              ref={textRef}
              className={BOX_CLASSES}
              value={body}
              onChange={(e) => editBody(e.target.value)}
            />
            {places.length > 0 && (
              <div className="space-y-2">
                <ul aria-label="Secret-like places" className="space-y-1 text-sm">
                  {places.map((p, i) => (
                    <li key={i}>
                      {`${p.field === "title" ? "Title" : "Text"}: ${FINDING_LABELS[p.kind]}, ${maskedPreview(
                        p.field === "title" ? title : body,
                        p,
                      )}`}
                    </li>
                  ))}
                </ul>
                <Button type="button" variant="outline" onClick={maskThem}>
                  Mask them
                </Button>
              </div>
            )}
          </div>
          <section aria-label="Preview" className="space-y-2">
            <h3 className="text-sm font-medium">Preview</h3>
            <div className="rounded-md border p-4">
              <EntryBody text={body} />
            </div>
          </section>
        </div>
        <div className="flex gap-2">
          <Button type="button" disabled={saving} onClick={() => void save()}>
            Save
          </Button>
          <Button variant="outline" asChild>
            <Link href={cancelHref}>Cancel</Link>
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
