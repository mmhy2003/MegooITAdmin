"use client";

import { EvidenceBlock } from "@/components/assistant/evidence-block";
import { Markdown } from "@/components/assistant/markdown";
import type { TranscriptRow } from "@/lib/assistant/api";

/** The messages of a chat: a person's words with their evidence, an agent's reply, and the reply being written. */

export function UserMessage({ row }: { row: TranscriptRow & { role: "user" } }) {
  const evidence = row.content.evidence ?? [];
  return (
    <div className="ml-auto flex w-full max-w-[85%] flex-col gap-2">
      <p className="self-end rounded-lg border border-cyan/40 bg-cyan/10 px-3 py-2 text-sm whitespace-pre-wrap">
        {row.content.text}
      </p>
      {evidence.map((piece, i) => (
        <EvidenceBlock key={i} evidence={piece} />
      ))}
    </div>
  );
}

export function AgentMessage({ text }: { text: string }) {
  return (
    <div className="max-w-[85%] rounded-lg border border-line bg-surface px-3 py-2">
      <Markdown text={text} />
    </div>
  );
}

/** The reply as far as the model has written it; a chat that joined late starts it with an ellipsis. */
export function PartialReply({ text, late }: { text: string; late: boolean }) {
  return (
    <div className="max-w-[85%] rounded-lg border border-dashed border-line bg-surface px-3 py-2">
      <p role="status" className="mb-1 text-xs font-semibold tracking-wide text-cyan-ink uppercase">
        Writing
      </p>
      <div data-testid="partial-reply">
        <Markdown text={late ? `… ${text}` : text} />
      </div>
    </div>
  );
}
