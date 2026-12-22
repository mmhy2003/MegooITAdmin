import type { PlatformRole } from "@/lib/access";
import type { AuditEvent } from "@/lib/audit/api";

/** Who reads the event: their platform role, if any, and their user ID. */
export type Reader = { role: PlatformRole | null; userId: string };

/** What the event panel links to, for this reader. */
export type EventLinks = {
  transcript: string | null;
  recording: string | null;
  approval: string | null;
  server: string | null;
  /** The knowledge base entry the event is about. */
  entry: string | null;
  output: boolean;
  change: boolean;
  chain: boolean;
  /** The agent or remote session, for "Only this session". */
  session: string | null;
  /** The human actor or the person the agent acted for, for "Only this person". */
  person: string | null;
};

/** The chain IDs an event carries, read as the server's `ids_of` reads them. */
function idsOf(e: AuditEvent) {
  const { context, target } = e;
  return {
    alert: (target?.type === "alert" ? target.id : null) ?? context.alert_id ?? null,
    agentSession: context.agent_session_id || (target?.type === "agent_session" ? target.id : null) || null,
    toolCall: context.tool_call_id || null,
    execution: context.execution_id || null,
    remoteSession: context.remote_session || null,
  };
}

export function linksOf(e: AuditEvent, reader: Reader): EventLinks {
  const ids = idsOf(e);
  const at = encodeURIComponent(e.time);
  const humanActor = e.actor.type === "human" ? e.actor.id : null;
  const sessionPerson = e.on_behalf_of?.id === reader.userId || humanActor === reader.userId;
  const platform = reader.role !== null;
  const server = (e.target?.type === "server" ? e.target.id : null) || e.context.server_id || null;
  return {
    transcript:
      ids.agentSession !== null && (platform || sessionPerson)
        ? `/assistant?session=${ids.agentSession}&at=${at}`
        : null,
    recording: ids.remoteSession !== null && platform ? `/audit/sessions/${ids.remoteSession}?at=${at}` : null,
    approval: ids.toolCall !== null ? `/approvals?proposal=${ids.toolCall}` : null,
    server: server !== null ? `/servers/${server}` : null,
    entry: e.target?.type === "kb_entry" && e.target.id ? `/knowledge-base/${e.target.id}` : null,
    output: ids.execution !== null,
    change: e.change !== null,
    chain: Object.values(ids).some((id) => id !== null),
    session: ids.agentSession ?? ids.remoteSession,
    person: humanActor ?? e.on_behalf_of?.id ?? null,
  };
}
