import { describe, expect, it } from "vitest";
import type { ProposalSummary, Reader } from "@/lib/assistant/api";
import { isLapsed, rowMeta, rowStatus, rowTitle, waitingRows } from "@/lib/inbox/rows";

const NOW = new Date("2026-12-14T10:00:00Z");

const reader: Reader = {
  may_approve: false,
  may_edit: false,
  may_reject: false,
  blocked_by: "not_an_approver",
  approvals_needed: 1,
  approvals_given: 0,
  code_needed: false,
};

function row(fields: Partial<ProposalSummary> = {}, readerFields: Partial<Reader> = {}): ProposalSummary {
  return {
    id: "p1",
    tool: "run_command",
    risk_class: "change",
    server_group_id: "g1",
    server_group_name: "Web",
    servers: ["web-1", "web-2"],
    step_count: 1,
    state: "waiting",
    created_at: "2026-12-14T09:00:00Z",
    approvers: [],
    reader: { ...reader, ...readerFields },
    expires_at: "2026-12-14T10:15:00Z",
    session_person: "Dana",
    ...fields,
  };
}

const mayApprove = { may_approve: true, blocked_by: null };

describe("isLapsed", () => {
  it("is true for a waiting row whose time has passed", () => {
    expect(isLapsed(row({ expires_at: "2026-12-14T09:59:59Z" }), NOW)).toBe(true);
    expect(isLapsed(row({ expires_at: "2026-12-14T10:00:00Z" }), NOW)).toBe(true);
  });

  it("is false for a waiting row with time left, one without an expiry, or a decided one", () => {
    expect(isLapsed(row(), NOW)).toBe(false);
    expect(isLapsed(row({ expires_at: null }), NOW)).toBe(false);
    expect(isLapsed(row({ state: "rejected", expires_at: "2026-12-14T09:00:00Z" }), NOW)).toBe(false);
  });
});

describe("rowStatus", () => {
  it("says Expired for a lapsed waiting row, even one the reader may approve", () => {
    expect(rowStatus(row({ expires_at: "2026-12-14T09:00:00Z" }, mayApprove), NOW)).toBe("Expired");
  });

  it("says Needs you when the reader may approve", () => {
    expect(rowStatus(row({}, mayApprove), NOW)).toBe("Needs you");
  });

  it("says why the reader may not approve a waiting row", () => {
    const status = (blocked_by: Reader["blocked_by"]) => rowStatus(row({}, { blocked_by }), NOW);
    expect(status("second_approver_needed")).toBe("You approved: a second approver is needed");
    expect(status("own_session_not_allowed")).toBe("Your own session: another approver decides");
    expect(status("not_an_approver")).toBe("Waiting for an approver");
    expect(status("server_removed")).toBe("A server was removed");
  });

  it("names the state of a decided row", () => {
    expect(rowStatus(row({ state: "run" }, mayApprove), NOW)).toBe("Run");
    expect(rowStatus(row({ state: "rejected" }), NOW)).toBe("Rejected");
    expect(rowStatus(row({ state: "expired" }), NOW)).toBe("Expired");
    expect(rowStatus(row({ state: "withdrawn" }), NOW)).toBe("Withdrawn");
    expect(rowStatus(row({ state: "approved" }), NOW)).toBe("Approved");
  });

  it("names the state of a waiting row with no reason given", () => {
    expect(rowStatus(row({}, { blocked_by: null }), NOW)).toBe("Waiting");
  });
});

describe("waitingRows", () => {
  it("drops lapsed rows and puts the ones the reader may approve first, each half newest first", () => {
    const items = [
      row({ id: "other-new", created_at: "2026-12-14T09:50:00Z" }),
      row({ id: "mine-old", created_at: "2026-12-14T09:10:00Z" }, mayApprove),
      row({ id: "lapsed", created_at: "2026-12-14T09:55:00Z", expires_at: "2026-12-14T09:59:00Z" }, mayApprove),
      row({ id: "other-old", created_at: "2026-12-14T09:20:00Z" }),
      row({ id: "mine-new", created_at: "2026-12-14T09:40:00Z" }, mayApprove),
    ];
    expect(waitingRows(items, NOW).map((item) => item.id)).toEqual(["mine-new", "mine-old", "other-new", "other-old"]);
  });

  it("leaves the list it was given as it was", () => {
    const items = [row({ id: "a" }), row({ id: "b", created_at: "2026-12-14T09:30:00Z" }, mayApprove)];
    waitingRows(items, NOW);
    expect(items.map((item) => item.id)).toEqual(["a", "b"]);
  });
});

describe("rowTitle and rowMeta", () => {
  it("names the tool and the servers", () => {
    expect(rowTitle(row())).toBe("run_command on web-1, web-2");
  });

  it("names the group and the session's person", () => {
    expect(rowMeta(row())).toBe("Web · for Dana");
  });

  it("says when there is no group or the account was removed", () => {
    expect(rowMeta(row({ server_group_name: null, session_person: null }))).toBe("No group · for a removed account");
  });
});
