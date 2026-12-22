import { describe, expect, it } from "vitest";
import type { AuditEvent } from "@/lib/audit/api";
import { linksOf, type Reader } from "@/lib/audit/links";

const PERSON = "u-person";
const OTHER = "u-other";
const SESSION = "s-agent-1";
const REMOTE = "r-remote-1";
const SERVER = "srv-1";
const TIME = "2026-12-15T10:20:30.123456+00:00";
const AT = encodeURIComponent(TIME);

const OWNER: Reader = { role: "owner", userId: "u-owner" };
const AUDITOR: Reader = { role: "auditor", userId: "u-auditor" };
const SESSION_PERSON: Reader = { role: null, userId: PERSON };
const OTHER_OPERATOR: Reader = { role: null, userId: OTHER };

function event(over: Partial<AuditEvent> = {}): AuditEvent {
  return {
    seq: 7,
    time: TIME,
    actor: { type: "agent", id: "profile:Ops", name: "Ops", details: {} },
    on_behalf_of: { id: PERSON, name: "Pat" },
    action: "tool_call.run",
    category: "agents",
    target: { type: "server", id: SERVER, name: "db-01" },
    context: { agent_session_id: SESSION, tool_call_id: "tc-1", execution_id: "ex-1" },
    source: { ip: null, user_agent: null, auth_method: null, mfa: null },
    reason: null,
    change: null,
    result: "success",
    result_detail: null,
    risk_class: "change",
    hash: "aa",
    prev_hash: "bb",
    ...over,
  };
}

describe("linksOf", () => {
  it("gives a platform role the transcript at the event's time", () => {
    for (const reader of [OWNER, AUDITOR]) {
      expect(linksOf(event(), reader).transcript).toBe(`/assistant?session=${SESSION}&at=${AT}`);
    }
  });

  it("gives the session's person the transcript, and another Operator none", () => {
    expect(linksOf(event(), SESSION_PERSON).transcript).toBe(`/assistant?session=${SESSION}&at=${AT}`);
    expect(linksOf(event(), OTHER_OPERATOR).transcript).toBeNull();
  });

  it("counts a person acting in their own session as the session's person", () => {
    const own = event({ actor: { type: "human", id: PERSON, name: "Pat", details: {} }, on_behalf_of: null });
    expect(linksOf(own, SESSION_PERSON).transcript).toBe(`/assistant?session=${SESSION}&at=${AT}`);
    expect(linksOf(own, OTHER_OPERATOR).transcript).toBeNull();
  });

  it("finds the agent session in the target too", () => {
    const started = event({
      action: "agent_session.started",
      target: { type: "agent_session", id: SESSION, name: "Disk" },
      context: {},
    });
    expect(linksOf(started, OWNER).transcript).toBe(`/assistant?session=${SESSION}&at=${AT}`);
    expect(linksOf(started, OWNER).session).toBe(SESSION);
  });

  it("gives the recording at the event's time to a platform role only", () => {
    const remote = event({
      actor: { type: "human", id: PERSON, name: "Pat", details: {} },
      on_behalf_of: null,
      context: { remote_session: REMOTE, server_id: SERVER },
      target: null,
    });
    expect(linksOf(remote, OWNER).recording).toBe(`/audit/sessions/${REMOTE}?at=${AT}`);
    expect(linksOf(remote, AUDITOR).recording).toBe(`/audit/sessions/${REMOTE}?at=${AT}`);
    expect(linksOf(remote, SESSION_PERSON).recording).toBeNull();
    expect(linksOf(remote, OTHER_OPERATOR).recording).toBeNull();
    expect(linksOf(remote, OWNER).session).toBe(REMOTE);
    expect(linksOf(remote, OWNER).server).toBe(`/servers/${SERVER}`);
  });

  it("links the approval, the server, the output and the chain to every reader", () => {
    for (const reader of [OWNER, AUDITOR, SESSION_PERSON, OTHER_OPERATOR]) {
      const links = linksOf(event(), reader);
      expect(links.approval).toBe("/approvals?proposal=tc-1");
      expect(links.server).toBe(`/servers/${SERVER}`);
      expect(links.output).toBe(true);
      expect(links.chain).toBe(true);
      expect(links.session).toBe(SESSION);
      expect(links.person).toBe(PERSON);
      expect(links.change).toBe(false);
    }
  });

  it("links a knowledge base entry's event to the entry's page", () => {
    const verified = event({
      actor: { type: "human", id: PERSON, name: "Pat", details: {} },
      on_behalf_of: null,
      action: "kb.entry_verified",
      target: { type: "kb_entry", id: "kb-1", name: "Disk cleanup" },
      context: {},
    });
    expect(linksOf(verified, OWNER).entry).toBe("/knowledge-base/kb-1");
    expect(linksOf(event(), OWNER).entry).toBeNull();
  });

  it("offers the change when the event has one", () => {
    expect(linksOf(event({ change: { before: "a", after: "b" } }), OWNER).change).toBe(true);
  });

  it("finds a chain from an alert alone", () => {
    const fired = event({
      actor: { type: "system", id: null, name: "alerts", details: {} },
      on_behalf_of: null,
      action: "alert.fired",
      target: { type: "alert", id: "al-1", name: "Disk full" },
      context: { server_id: SERVER },
    });
    const links = linksOf(fired, OWNER);
    expect(links.chain).toBe(true);
    expect(links.server).toBe(`/servers/${SERVER}`);
    expect(links.person).toBeNull();
    expect(links.session).toBeNull();
    expect(links.output).toBe(false);
    expect(links.approval).toBeNull();
  });

  it("offers nothing for an event without IDs", () => {
    const signIn = event({
      actor: { type: "human", id: PERSON, name: "Pat", details: {} },
      on_behalf_of: null,
      action: "auth.signed_in",
      target: null,
      context: {},
    });
    expect(linksOf(signIn, OWNER)).toEqual({
      transcript: null,
      recording: null,
      approval: null,
      server: null,
      entry: null,
      output: false,
      change: false,
      chain: false,
      session: null,
      person: PERSON,
    });
  });
});
