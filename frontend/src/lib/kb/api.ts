import { ApiError, apiFetch } from "@/lib/api";
import type { FindingKind } from "@/lib/assistant/api";
import type { KbFilters } from "@/lib/kb/filters";

/** The knowledge base of `/api/kb`: entries, their versions and the review queue. */

export const ENTRY_TYPES = ["server_profile", "resolution", "runbook", "interaction_summary"] as const;
export type EntryType = (typeof ENTRY_TYPES)[number];
/** `platform` is the state and the author of what no person or agent wrote. */
export type EntryState = "verified" | "unreviewed" | "platform";
export type AuthorType = "human" | "agent" | "platform";

/** A linked server; `id` is null when the server was removed since the version was saved. */
export type ServerRef = { id: string | null; name: string };
export type KbVerification = { at: string; by_name: string | null; version: number };

export type KbEntry = {
  id: string;
  group_id: string | null;
  group_name: string | null;
  type: EntryType;
  title: string;
  tags: string[];
  servers: ServerRef[];
  state: EntryState;
  stale: boolean;
  /** Whether a profile's facts are old; false for an entry without facts. */
  facts_out_of_date: boolean;
  /** The number of sessions in which a resolution worked. */
  worked_count: number;
  last_verified: KbVerification | null;
  current_version: number;
  author_type: AuthorType;
  author_name: string;
  /** The number of redactor markers and secret-like markers in the current version. */
  redacted: number;
  masked: number;
  created_at: string;
  updated_at: string;
  can_manage: boolean;
};
/** What the platform knows of a profile's server: `at` is when the server told it, `refreshed_at` the last look. */
export type KbFacts = {
  lines: { label: string; value: string }[];
  at: string;
  refreshed_at: string;
  out_of_date: boolean;
};
/** A session in which a resolution solved the problem; what the person may not see is null. */
export type KbWorked = {
  at: string;
  version: number;
  evidence: string;
  server: string | null;
  group: string | null;
  profile_name: string;
  agent_session_id: string | null;
};
/** A command that ran for a resolution; `audit_event` is null when the person may not see that event. */
export type KbCommand = {
  execution_id: string;
  server: string;
  /** Redacted, and a file write's path alone; null while the vault cannot check it. */
  command: string | null;
  exit_status: number | null;
  error: string | null;
  timed_out: boolean | null;
  finished_at: string | null;
  linked_version: number;
  audit_event: number | null;
};
/** Another entry that this one links to. */
export type EntryRef = { id: string; title: string };
export type KbEntryDetail = KbEntry & {
  body: string;
  facts: KbFacts | null;
  /** Newest first. */
  worked: KbWorked[];
  /** In the order they ran. */
  commands: KbCommand[];
  /** The session an interaction summary is about. */
  agent_session: { id: string; title: string | null; ended_at: string | null } | null;
  /** The resolution a runbook was made from, and the runbook made from a resolution; null when not readable. */
  promoted_from: EntryRef | null;
  promoted_to: EntryRef | null;
};
/** A save's answer: the entry and the markers the save wrote. */
export type KbSaved = KbEntryDetail & { markers: string[] };
export type KbVersion = {
  number: number;
  title: string;
  tags: string[];
  servers: ServerRef[];
  author_type: AuthorType;
  author_name: string;
  created_at: string;
  redacted: number;
  masked: number;
  restored_from: number | null;
  verified_at: string | null;
  verified_by_name: string | null;
};
export type KbVersionDetail = KbVersion & { body: string };
/** A part of an excerpt; `match` when it is a word the search looked for. */
export type ExcerptPiece = { text: string; match: boolean };
/** An entry of the list; `excerpt` is null without a text to look for. */
export type KbHit = KbEntry & { excerpt: ExcerptPiece[] | null };
export type KbPage = { items: KbHit[]; has_more: boolean };
export type KbReview = { unreviewed: KbEntry[]; stale: KbEntry[]; ready_to_promote: KbEntry[] };

type Draft = { title: string; body: string; tags: string[]; server_ids: string[] };
/** `promoted_from` is the resolution a runbook is made from. */
export type NewEntry = Draft & { group_id: string | null; type: EntryType; promoted_from?: string };
/** `base_version` is the version the person edited, so a save over a newer one is refused. */
export type EntryChange = Draft & { base_version: number };

/** A save refused because it holds secret-like text: the redacted title and body, and where each finding is. */
export type SecretLikeRefusal = {
  reason: "secret_like";
  title: string;
  body: string;
  findings: { field: "title" | "body"; kind: FindingKind; start: number; end: number }[];
};

const FILTER_KEYS = ["q", "type", "state", "group", "server", "tag"] as const;

/** One page of entries; blank filters and the first page stay out of the query. */
export function listEntries(f: KbFilters, page: number): Promise<KbPage> {
  const params = new URLSearchParams();
  for (const key of FILTER_KEYS) {
    const value = f[key];
    if (value) params.set(key, value);
  }
  if (page > 1) params.set("page", String(page));
  const query = params.toString();
  return apiFetch<KbPage>(query ? `/kb/entries?${query}` : "/kb/entries");
}

export function getEntry(id: string): Promise<KbEntryDetail> {
  return apiFetch<KbEntryDetail>(`/kb/entries/${id}`);
}

/** The entry's versions, newest first. */
export function listVersions(id: string): Promise<KbVersion[]> {
  return apiFetch<KbVersion[]>(`/kb/entries/${id}/versions`);
}

export function getVersion(id: string, number: number): Promise<KbVersionDetail> {
  return apiFetch<KbVersionDetail>(`/kb/entries/${id}/versions/${number}`);
}

export function getReview(): Promise<KbReview> {
  return apiFetch<KbReview>("/kb/review");
}

/** A 422 refusal reads with `isSecretLike`. */
export function createEntry(body: NewEntry): Promise<KbSaved> {
  return apiFetch<KbSaved>("/kb/entries", { method: "POST", body });
}

/** A 422 refusal reads with `isSecretLike`. */
export function changeEntry(id: string, body: EntryChange): Promise<KbSaved> {
  return apiFetch<KbSaved>(`/kb/entries/${id}`, { method: "PUT", body });
}

/** Verifies `version`, which must be the entry's current version. */
export function verifyEntry(id: string, version: number): Promise<KbEntry> {
  return apiFetch<KbEntry>(`/kb/entries/${id}/verify`, { method: "POST", body: { version } });
}

/** Saves `version` again as the newest; `baseVersion` is the current version the person saw. */
export function restoreEntry(id: string, version: number, baseVersion: number): Promise<KbSaved> {
  return apiFetch<KbSaved>(`/kb/entries/${id}/restore`, {
    method: "POST",
    body: { version, base_version: baseVersion },
  });
}

export function deleteEntry(id: string): Promise<void> {
  return apiFetch<void>(`/kb/entries/${id}`, { method: "DELETE" });
}

/** Whether an error is a save refused as secret-like; its `body.detail` is then the refusal. */
export function isSecretLike(e: unknown): e is ApiError & { body: { detail: SecretLikeRefusal } } {
  if (!(e instanceof ApiError) || e.status !== 422) return false;
  const detail = e.body.detail;
  return detail !== null && typeof detail === "object" && (detail as { reason?: unknown }).reason === "secret_like";
}
