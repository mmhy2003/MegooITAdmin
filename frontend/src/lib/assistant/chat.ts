import { ApiError } from "@/lib/api";
import {
  type AgentSession,
  approveProposal,
  editCommand,
  endSession,
  type EvidenceIn,
  type Finding,
  type Proposal,
  type ProposalSummary,
  rejectProposal,
  secretLikeOf,
  sendMessage,
  type SessionHeader,
  startSession,
  stopTurn,
  type TranscriptRow,
} from "@/lib/assistant/api";
import { reference, replaceFinding } from "@/lib/assistant/findings";
import { AgentSessionSocket, type AgentSocketOptions, type SessionMessage } from "@/lib/assistant/socket";

/** A piece of evidence attached to the draft, before the API redacts it. */
export type EvidenceDraft = {
  id: string;
  kind: "terminal" | "logs" | "alert";
  serverId: string;
  serverName: string;
  label: string;
  text: string;
  lines: number;
  remoteSessionId: string | null;
  /** The alert an `alert` piece stands for; the API writes its text. */
  alertId: string | null;
};
/** What the person is writing; `about` names the server a new chat was opened on. */
export type ChatDraft = {
  text: string;
  evidence: EvidenceDraft[];
  about: { serverId: string; serverName: string } | null;
};
export type ChatSnapshot = {
  sessionId: string | null;
  session: SessionHeader | null;
  rows: TranscriptRow[];
  /** The agent's reply as far as it is written; `late` when the chat joined after the reply began. */
  partial: { text: string; late: boolean } | null;
  proposals: Record<string, ProposalSummary | Proposal>;
  socket: "idle" | "connecting" | "live" | "reconnecting" | "closed";
  draft: ChatDraft;
  sending: boolean;
  /** The findings of the last refused message, on the exact text sent. */
  findings: { text: string; findings: Finding[] } | null;
  error: string | null;
  /** The socket refused the session: it is missing or not the reader's. */
  refused: boolean;
};
export const MAX_EVIDENCE = 5;

export type ChatOptions = {
  sessionId?: string | null;
  about?: ChatDraft["about"];
  onChange?: () => void;
  location?: Pick<Location, "protocol" | "host">;
  socket?: (options: AgentSocketOptions) => AgentSessionSocket;
};

function errorDetail(e: unknown): string {
  return e instanceof ApiError ? e.detail : "unexpected";
}

/** The rows of both, each `seq` once, in order. */
function mergeRows(rows: TranscriptRow[], more: TranscriptRow[]): TranscriptRow[] {
  const bySeq = new Map(rows.map((row) => [row.seq, row]));
  for (const row of more) bySeq.set(row.seq, row);
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

function headerOf({ messages, ...header }: AgentSession): SessionHeader {
  void messages;
  return header;
}

function evidenceIn(piece: EvidenceDraft): EvidenceIn {
  if (piece.kind === "terminal") {
    return { kind: "terminal", remote_session_id: piece.remoteSessionId ?? "", text: piece.text };
  }
  if (piece.kind === "alert") return { kind: "alert", alert_id: piece.alertId ?? "" };
  return { kind: "logs", server_id: piece.serverId, label: piece.label, text: piece.text };
}

/**
 * One chat with an agent, kept outside React: it sends the draft, follows its session over the session socket and
 * decides proposals. `snapshot()` is the same object until something changes, as `useSyncExternalStore` needs.
 */
export class Chat {
  readonly #onChange: (() => void) | undefined;
  readonly #socket: AgentSessionSocket;
  #listeners = new Set<() => void>();
  #state: ChatSnapshot;
  /** The next partial reply began before the chat joined: set by a `session` message of a turn in progress. */
  #lateNext = false;
  #nextEvidence = 0;

  constructor(options: ChatOptions = {}) {
    this.#onChange = options.onChange;
    const make = options.socket ?? ((o: AgentSocketOptions) => new AgentSessionSocket(o));
    this.#socket = make({
      onMessage: (m) => this.#onMessage(m),
      onStatus: (socket) => this.#set({ socket }),
      location: options.location,
    });
    this.#state = {
      sessionId: null,
      session: null,
      rows: [],
      partial: null,
      proposals: {},
      socket: "idle",
      draft: { text: "", evidence: [], about: options.about ?? null },
      sending: false,
      findings: null,
      error: null,
      refused: false,
    };
    if (options.sessionId) this.open(options.sessionId);
  }

  subscribe(listener: () => void): () => void {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }

  snapshot(): ChatSnapshot {
    return this.#state;
  }

  /** Show another session, from its first row. */
  open(sessionId: string): void {
    this.#lateNext = false;
    this.#set({
      sessionId,
      session: null,
      rows: [],
      partial: null,
      proposals: {},
      draft: { ...this.#state.draft, about: null },
      findings: null,
      error: null,
      refused: false,
    });
    this.#socket.watch(sessionId, 0);
  }

  setText(text: string): void {
    const kept = this.#state.findings;
    const findings = kept !== null && kept.text === text ? kept : null;
    this.#set({ draft: { ...this.#state.draft, text }, findings });
  }

  clearAbout(): void {
    this.#set({ draft: { ...this.#state.draft, about: null } });
  }

  /** Attach a piece of evidence; false when the draft already holds MAX_EVIDENCE, or an alert and this is one. */
  addEvidence(piece: Omit<EvidenceDraft, "id">): boolean {
    const { draft } = this.#state;
    if (draft.evidence.length >= MAX_EVIDENCE) return false;
    if (piece.kind === "alert" && draft.evidence.some((held) => held.kind === "alert")) return false;
    this.#nextEvidence += 1;
    this.#set({ draft: { ...draft, evidence: [...draft.evidence, { ...piece, id: `e${this.#nextEvidence}` }] } });
    return true;
  }

  removeEvidence(id: string): void {
    const { draft } = this.#state;
    this.#set({ draft: { ...draft, evidence: draft.evidence.filter((piece) => piece.id !== id) } });
  }

  /** Send the draft: a new chat starts its session with `profileId`; `allowSecretLike` sends secret-like text too. */
  async send(options: { profileId?: string; allowSecretLike?: boolean } = {}): Promise<void> {
    const { sessionId, draft } = this.#state;
    if (this.#state.sending) return;
    const message =
      sessionId === null && draft.about !== null ? `About ${draft.about.serverName}.\n${draft.text}` : draft.text;
    const body = {
      message,
      evidence: draft.evidence.map(evidenceIn),
      allow_secret_like: options.allowSecretLike ?? false,
    };
    this.#set({ sending: true, error: null });
    let answer: AgentSession;
    try {
      if (sessionId !== null) answer = await sendMessage(sessionId, body);
      else if (options.profileId !== undefined) answer = await startSession(options.profileId, body);
      else throw new ApiError(0, "no_profile");
    } catch (e) {
      const findings = secretLikeOf(e);
      if (findings === null) {
        this.#set({ sending: false, error: errorDetail(e) });
        return;
      }
      // The about line is now part of the text the findings point into, so it moves into the draft.
      const kept = { ...draft, text: message, about: null };
      this.#set({ sending: false, findings: { text: message, findings }, draft: kept });
      return;
    }
    const rows = mergeRows(this.#state.rows, answer.messages);
    this.#set({
      sessionId: answer.id,
      session: headerOf(answer),
      rows,
      sending: false,
      findings: null,
      draft: { text: "", evidence: [], about: null },
    });
    const after = rows.length > 0 ? rows[rows.length - 1].seq : 0;
    if (sessionId === null) this.#socket.watch(answer.id, after);
    else this.#socket.setAfter(after);
  }

  /** Put a vault reference to the stored secret in place of finding `index`. */
  storeFinding(index: number, secretName: string): void {
    this.#replaceFinding(index, reference(secretName));
  }

  removeFinding(index: number): void {
    this.#replaceFinding(index, "");
  }

  async stop(): Promise<void> {
    await this.#sessionCall(stopTurn);
  }

  async end(): Promise<void> {
    await this.#sessionCall(endSession);
  }

  /** Each decision answers its refusal, or null once the answered proposal is in place. */
  approve(id: string, code: string | null): Promise<unknown | null> {
    return this.#decide(approveProposal(id, code));
  }

  editCommand(id: string, step: number, command: string): Promise<unknown | null> {
    return this.#decide(editCommand(id, step, command));
  }

  reject(id: string, reason: string): Promise<unknown | null> {
    return this.#decide(rejectProposal(id, reason));
  }

  dispose(): void {
    this.#socket.close();
    this.#listeners.clear();
  }

  #replaceFinding(index: number, replacement: string): void {
    const { findings, draft } = this.#state;
    if (findings === null || index < 0 || index >= findings.findings.length) return;
    const next = replaceFinding(findings.text, findings.findings, index, replacement);
    this.#set({ findings: next, draft: { ...draft, text: next.text } });
  }

  async #sessionCall(call: (id: string) => Promise<AgentSession>): Promise<void> {
    const { sessionId } = this.#state;
    if (sessionId === null) return;
    try {
      const answer = await call(sessionId);
      if (this.#state.sessionId !== sessionId) return;
      this.#set({ session: headerOf(answer), rows: mergeRows(this.#state.rows, answer.messages), error: null });
    } catch (e) {
      this.#set({ error: errorDetail(e) });
    }
  }

  async #decide(call: Promise<Proposal>): Promise<unknown | null> {
    try {
      const proposal = await call;
      this.#set({ proposals: { ...this.#state.proposals, [proposal.id]: proposal } });
      return null;
    } catch (e) {
      return e;
    }
  }

  #onMessage(message: SessionMessage): void {
    const state = this.#state;
    switch (message.type) {
      case "session": {
        if (message.session.id !== state.sessionId) return;
        const proposals: ChatSnapshot["proposals"] = {};
        for (const summary of message.proposals) {
          // A full proposal the chat holds already (a run card with its output open) stays while its state holds.
          const held = state.proposals[summary.id];
          const keep = held !== undefined && "steps" in held && held.state === summary.state;
          proposals[summary.id] = keep ? held : summary;
        }
        for (const proposal of message.open) proposals[proposal.id] = proposal;
        // A reconnect watches from the last row, so the rows it brings add to those the chat has.
        const rows = mergeRows(state.rows, message.rows);
        this.#lateNext = message.session.turn_in_progress;
        this.#set({ session: message.session, rows, proposals, partial: null, refused: false });
        this.#follow(rows);
        return;
      }
      case "rows": {
        const rows = mergeRows(state.rows, message.rows);
        const session =
          state.session === null
            ? null
            : {
                ...state.session,
                ...message.totals,
                turn_in_progress: message.turn_in_progress,
                ended_at: message.ended_at,
                write_ups: message.write_ups,
              };
        // A change of the write-ups alone says nothing about the reply being written.
        const turnMoved = message.rows.length > 0 || state.session?.turn_in_progress !== message.turn_in_progress;
        if (turnMoved) this.#lateNext = false;
        this.#set({ rows, session, partial: turnMoved ? null : state.partial });
        this.#follow(rows);
        return;
      }
      case "text": {
        const partial = state.partial ?? { text: "", late: this.#lateNext };
        this.#set({ partial: { ...partial, text: partial.text + message.text } });
        return;
      }
      case "proposal":
        this.#set({ proposals: { ...state.proposals, [message.proposal.id]: message.proposal } });
        return;
      case "refused":
        this.#set({ refused: true });
        return;
      case "error":
        this.#set({ error: message.detail });
        return;
    }
  }

  #follow(rows: TranscriptRow[]): void {
    if (rows.length > 0) this.#socket.setAfter(rows[rows.length - 1].seq);
  }

  #set(change: Partial<ChatSnapshot>): void {
    this.#state = { ...this.#state, ...change };
    for (const listener of this.#listeners) listener();
    this.#onChange?.();
  }
}
