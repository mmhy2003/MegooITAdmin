import { describe, expect, it } from "vitest";
import type { GivenEntry, ToolCallAsked, TranscriptRow } from "@/lib/assistant/api";
import { timeline } from "@/lib/assistant/timeline";

const BASE = { author_id: null, tool_call_id: null, input_tokens: null, output_tokens: null, cost_microusd: null };
const AT = "2026-12-13T10:00:00Z";

function user(seq: number, text: string): TranscriptRow {
  return { ...BASE, seq, created_at: AT, role: "user", content: { text } };
}

function agent(seq: number, text: string | null, calls: ToolCallAsked[] = []): TranscriptRow {
  return { ...BASE, seq, created_at: AT, role: "assistant", content: { text, tool_calls: calls } };
}

function tool(
  seq: number,
  callId: string,
  name: string,
  answer: unknown,
  proposalId: string | null = null,
): TranscriptRow {
  return {
    ...BASE,
    seq,
    created_at: AT,
    tool_call_id: proposalId,
    role: "tool",
    content: { call_id: callId, tool: name, is_error: false, answer },
  };
}

function note(seq: number, event: string, reason: string | null): TranscriptRow {
  return { ...BASE, seq, created_at: AT, role: "system", content: { event, reason } };
}

function call(id: string, name: string): ToolCallAsked {
  return { id, name, arguments: {} };
}

describe("timeline", () => {
  it("places user, agent and read items in seq order", () => {
    const rows = [
      tool(3, "c1", "list_servers", { servers: [] }),
      agent(2, "Let me look.", [call("c1", "list_servers")]),
      user(1, "Hello"),
      agent(4, "Done."),
    ];
    const items = timeline(rows, []);
    expect(items.map((i) => [i.kind, i.key])).toEqual([
      ["user", "row-1"],
      ["agent", "row-2"],
      ["read", "call-c1"],
      ["agent", "row-4"],
    ]);
    const read = items[2];
    expect(read.kind === "read" && read.answer?.answer).toEqual({ servers: [] });
    const said = items[1];
    expect(said.kind === "agent" && said.text).toBe("Let me look.");
  });

  it("gives no agent item for an assistant row with blank text", () => {
    const items = timeline([user(1, "hi"), agent(2, "   ", [call("c1", "list_servers")])], []);
    expect(items.map((i) => i.kind)).toEqual(["user", "read"]);
    const read = items[1];
    expect(read.kind === "read" && read.answer).toBeNull();
  });

  it("puts a proposal with a tool row at that call", () => {
    const rows = [
      agent(1, null, [call("c1", "run_command")]),
      tool(2, "c1", "run_command", { outcome: "run" }, "p1"),
      agent(3, "It ran."),
    ];
    const items = timeline(rows, [{ id: "p1", tool: "run_command", created_at: AT }]);
    expect(items.map((i) => i.key)).toEqual(["card-p1", "row-3"]);
    const card = items[0];
    expect(card.kind === "card" && card.proposalId).toBe("p1");
  });

  it("puts a waiting proposal at the first unanswered call of its tool in the last assistant row", () => {
    const rows = [
      agent(1, null, [call("old", "run_command")]),
      agent(2, "Checking.", [call("c1", "list_servers"), call("c2", "run_command")]),
    ];
    const items = timeline(rows, [{ id: "p1", tool: "run_command", created_at: AT }]);
    expect(items.map((i) => i.key)).toEqual(["call-old", "row-2", "call-c1", "card-p1"]);
    expect(items[0].kind).toBe("read");
  });

  it("gives two run_command calls the two proposals, oldest first", () => {
    const rows = [agent(1, null, [call("c1", "run_command"), call("c2", "run_command")])];
    const items = timeline(rows, [
      { id: "newer", tool: "run_command", created_at: "2026-12-13T10:00:02Z" },
      { id: "older", tool: "run_command", created_at: "2026-12-13T10:00:01Z" },
    ]);
    expect(items.map((i) => i.key)).toEqual(["card-older", "card-newer"]);
  });

  it("never puts a proposal with a tool row at a waiting call", () => {
    const rows = [
      agent(1, null, [call("c1", "run_command"), call("c2", "run_command")]),
      tool(2, "c2", "run_command", { outcome: "run" }, "p1"),
    ];
    const items = timeline(rows, [{ id: "p1", tool: "run_command", created_at: AT }]);
    expect(items.map((i) => i.key)).toEqual(["call-c1", "card-p1"]);
    expect(items[0].kind).toBe("proposing");
  });

  it("shows a blocked tool answer as a blocked item with reason, rule and server", () => {
    const rows = [
      agent(1, null, [call("c1", "run_command")]),
      tool(2, "c1", "run_command", { outcome: "blocked", reason: "forbidden", rule: "rm_root", server: "web-1" }),
    ];
    const items = timeline(rows, []);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      kind: "blocked",
      key: "call-c1",
      reason: "forbidden",
      rule: "rm_root",
      server: "web-1",
    });
  });

  it("reads a blocked answer without rule or server as nulls", () => {
    const rows = [
      agent(1, null, [call("c1", "run_command")]),
      tool(2, "c1", "run_command", { outcome: "blocked", reason: "x" }),
    ];
    expect(timeline(rows, [])[0]).toMatchObject({ kind: "blocked", rule: null, server: null });
  });

  it("makes system rows note items", () => {
    const items = timeline([note(1, "turn_stopped", "stopped by the person")], []);
    expect(items).toEqual([{ kind: "note", key: "row-1", event: "turn_stopped", reason: "stopped by the person" }]);
  });

  it("keeps what was given after the message it was found for, and not as a note", () => {
    const entries: GivenEntry[] = [
      { entry_id: "e1", version: 2, type: "resolution", title: "Disk full", state: "verified", servers: ["web-1"] },
    ];
    const given: TranscriptRow = {
      ...BASE,
      seq: 2,
      created_at: AT,
      role: "system",
      content: { event: "knowledge_given", reason: null, entries },
    };
    const items = timeline([agent(3, "Looking."), given, user(1, "The disk is full"), user(4, "And now?")], []);
    expect(items.map((i) => [i.kind, i.key])).toEqual([
      ["user", "row-1"],
      ["given", "row-2"],
      ["agent", "row-3"],
      ["user", "row-4"],
    ]);
    expect(items[1]).toEqual({ kind: "given", key: "row-2", entries });
  });

  it("appends a proposal never placed as a card", () => {
    const items = timeline([user(1, "hi")], [{ id: "p9", tool: "run_command", created_at: AT }]);
    expect(items.map((i) => i.key)).toEqual(["row-1", "card-p9"]);
  });

  it("shows a proposal-tool call with neither row nor proposal as proposing", () => {
    const items = timeline([agent(1, null, [call("c1", "write_file")])], []);
    expect(items).toEqual([{ kind: "proposing", key: "call-c1", call: call("c1", "write_file") }]);
  });

  it("gives every item a unique key", () => {
    const rows = [
      user(1, "hi"),
      agent(2, "Looking.", [call("c1", "list_servers"), call("c2", "run_command"), call("c3", "read_file")]),
      tool(3, "c1", "list_servers", []),
      tool(4, "c2", "run_command", { outcome: "run" }, "p1"),
      note(5, "turn_failed", null),
    ];
    const items = timeline(rows, [
      { id: "p1", tool: "run_command", created_at: AT },
      { id: "p2", tool: "read_file", created_at: AT },
      { id: "p3", tool: "write_file", created_at: AT },
    ]);
    const keys = items.map((i) => i.key);
    expect(new Set(keys).size).toBe(keys.length);
    expect(keys).toEqual(["row-1", "row-2", "call-c1", "card-p1", "card-p2", "row-5", "card-p3"]);
  });
});
