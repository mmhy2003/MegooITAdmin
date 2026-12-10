import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/api";
import {
  type ApprovalPolicy,
  approverWarning,
  DESTRUCTIVE_LABELS,
  readApprovalPolicy,
  saveApprovalPolicy,
} from "@/lib/approvals";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const WARNING = "Only one person may approve here: destructive proposals will expire until you lower this setting.";

function policy(destructive_approval: ApprovalPolicy["destructive_approval"]): ApprovalPolicy {
  return { destructive_approval, own_session_approvals: true };
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(undefined);
});

describe("DESTRUCTIVE_LABELS", () => {
  it("names the three rules", () => {
    expect(DESTRUCTIVE_LABELS).toEqual({
      one_with_code: "One approver with a code",
      two_approvers: "Two approvers",
      two_approvers_with_codes: "Two approvers, each with a code",
    });
  });
});

describe("approverWarning", () => {
  it("warns when a rule needs two people and only one may approve", () => {
    expect(approverWarning(policy("two_approvers"), 1)).toBe(WARNING);
    expect(approverWarning(policy("two_approvers_with_codes"), 1)).toBe(WARNING);
    expect(approverWarning(policy("two_approvers_with_codes"), 0)).toBe(WARNING);
  });

  it("says nothing when two people may approve", () => {
    expect(approverWarning(policy("two_approvers"), 2)).toBeNull();
    expect(approverWarning(policy("two_approvers_with_codes"), 3)).toBeNull();
  });

  it("says nothing when one approver is enough", () => {
    expect(approverWarning(policy("one_with_code"), 1)).toBeNull();
  });

  it("says nothing when the count is not known", () => {
    expect(approverWarning(policy("two_approvers"), null)).toBeNull();
  });
});

describe("requests", () => {
  it("reads a group's policy", async () => {
    vi.mocked(apiFetch).mockResolvedValue(policy("two_approvers"));

    await expect(readApprovalPolicy("g-1")).resolves.toEqual(policy("two_approvers"));
    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-1/approval-policy");
  });

  it("replaces a group's policy with PUT", async () => {
    const next: ApprovalPolicy = { destructive_approval: "one_with_code", own_session_approvals: false };
    vi.mocked(apiFetch).mockResolvedValue(next);

    await expect(saveApprovalPolicy("g-1", next)).resolves.toEqual(next);
    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-1/approval-policy", { method: "PUT", body: next });
  });
});
