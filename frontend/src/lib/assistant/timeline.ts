import type { GivenEntry, ToolCallAsked, ToolContent, TranscriptRow } from "@/lib/assistant/api";

/** Where each row, tool call and proposal of an agent session sits in its chat. */

/** The tools whose calls wait for a person as proposals. */
export const PROPOSAL_TOOLS = ["run_command", "read_file", "write_file", "read_logs", "list_processes"];

export type TimelineItem =
  | { kind: "user"; key: string; row: TranscriptRow & { role: "user" } }
  | { kind: "agent"; key: string; row: TranscriptRow & { role: "assistant" }; text: string }
  | { kind: "read"; key: string; call: ToolCallAsked; answer: ToolContent | null }
  | { kind: "card"; key: string; proposalId: string }
  | { kind: "proposing"; key: string; call: ToolCallAsked }
  | { kind: "blocked"; key: string; call: ToolCallAsked; reason: string; rule: string | null; server: string | null }
  | { kind: "given"; key: string; entries: GivenEntry[] }
  | { kind: "note"; key: string; event: string; reason: string | null };

type PlacedProposal = { id: string; tool: string; created_at: string };

function stringOr(value: unknown, fallback: string | null): string | null {
  return typeof value === "string" ? value : fallback;
}

export function timeline(rows: TranscriptRow[], proposals: PlacedProposal[]): TimelineItem[] {
  const ordered = [...rows].sort((a, b) => a.seq - b.seq);
  const toolRows = new Map<string, TranscriptRow & { role: "tool" }>();
  for (const row of ordered) if (row.role === "tool") toolRows.set(row.content.call_id, row);
  let lastAgentSeq: number | null = null;
  for (const row of ordered) if (row.role === "assistant") lastAgentSeq = row.seq;

  const known = new Set(proposals.map((p) => p.id));
  // A proposal answered by a tool row sits at that row's call, never at a call still waiting.
  const placed = new Set<string>();
  const answered = new Set<string>();
  for (const row of toolRows.values()) if (row.tool_call_id !== null) answered.add(row.tool_call_id);
  const oldestFirst = [...proposals].sort((a, b) => a.created_at.localeCompare(b.created_at));

  const items: TimelineItem[] = [];
  for (const row of ordered) {
    const key = `row-${row.seq}`;
    if (row.role === "user") {
      items.push({ kind: "user", key, row });
    } else if (row.role === "system" && row.content.event === "knowledge_given") {
      items.push({ kind: "given", key, entries: row.content.entries ?? [] });
    } else if (row.role === "system") {
      items.push({ kind: "note", key, event: row.content.event, reason: row.content.reason });
    } else if (row.role === "assistant") {
      const text = row.content.text ?? "";
      if (text.trim() !== "") items.push({ kind: "agent", key, row, text });
      for (const call of row.content.tool_calls) {
        items.push(callItem(call, row.seq === lastAgentSeq));
      }
    }
  }
  for (const p of oldestFirst) if (!placed.has(p.id)) items.push(card(p.id));
  return items;

  function card(proposalId: string): TimelineItem {
    placed.add(proposalId);
    return { kind: "card", key: `card-${proposalId}`, proposalId };
  }

  function callItem(call: ToolCallAsked, inLastAgentRow: boolean): TimelineItem {
    const key = `call-${call.id}`;
    const toolRow = toolRows.get(call.id);
    if (toolRow !== undefined) {
      const answer = toolRow.content.answer;
      if (answer !== null && typeof answer === "object" && (answer as Record<string, unknown>).outcome === "blocked") {
        const fields = answer as Record<string, unknown>;
        return {
          kind: "blocked",
          key,
          call,
          reason: stringOr(fields.reason, "") ?? "",
          rule: stringOr(fields.rule, null),
          server: stringOr(fields.server, null),
        };
      }
      const proposalId = toolRow.tool_call_id;
      if (proposalId !== null && known.has(proposalId)) return card(proposalId);
      return { kind: "read", key, call, answer: toolRow.content };
    }
    if (inLastAgentRow && PROPOSAL_TOOLS.includes(call.name)) {
      const waiting = oldestFirst.find((p) => p.tool === call.name && !placed.has(p.id) && !answered.has(p.id));
      return waiting !== undefined ? card(waiting.id) : { kind: "proposing", key, call };
    }
    return { kind: "read", key, call, answer: null };
  }
}
