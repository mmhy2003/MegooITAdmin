import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApprovalPolicyDialog } from "@/components/settings/approval-policy-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { ApprovalPolicy } from "@/lib/approvals";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const GROUP = { id: "g-production", name: "production" };
const SAVED: ApprovalPolicy = { destructive_approval: "two_approvers_with_codes", own_session_approvals: true };
const WARNING = "Only one person may approve here: destructive proposals will expire until you lower this setting.";
const OWN_SESSION = "A person may approve proposals from their own agent session";

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function mockApi(put: (body: unknown) => Promise<unknown> = async (body) => body, saved = SAVED) {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: { method?: string; body?: unknown }) => {
    if (path !== "/server-groups/g-production/approval-policy") throw new Error(`unexpected ${path}`);
    return init?.method === "PUT" ? put(init.body) : saved;
  });
}

function renderDialog(approvers: number | null = 3) {
  const onOpenChange = vi.fn();
  render(<ApprovalPolicyDialog group={GROUP} approvers={approvers} open onOpenChange={onOpenChange} />);
  return { user: userEvent.setup(), onOpenChange };
}

describe("ApprovalPolicyDialog", () => {
  it("shows the group's current rule and switch, with their help", async () => {
    mockApi(undefined, { destructive_approval: "two_approvers", own_session_approvals: false });
    renderDialog();

    expect(screen.getByRole("heading", { name: "Approvals of production" })).toBeInTheDocument();
    expect(await screen.findByRole("radio", { name: "Two approvers" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "One approver with a code" })).not.toBeChecked();
    expect(screen.getByRole("radio", { name: "Two approvers, each with a code" })).not.toBeChecked();
    const own = screen.getByRole("switch", { name: OWN_SESSION });
    expect(own).not.toBeChecked();
    expect(screen.getByText(/marked in the audit log/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("sends the whole policy with PUT and closes", async () => {
    mockApi();
    const { user, onOpenChange } = renderDialog();

    await user.click(await screen.findByRole("radio", { name: "One approver with a code" }));
    await user.click(screen.getByRole("switch", { name: OWN_SESSION }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-production/approval-policy", {
      method: "PUT",
      body: { destructive_approval: "one_with_code", own_session_approvals: false },
    });
  });

  it("warns when the rule needs two people and only one may approve", async () => {
    mockApi(undefined, { destructive_approval: "one_with_code", own_session_approvals: true });
    const { user } = renderDialog(1);

    await screen.findByRole("radio", { name: "One approver with a code" });
    expect(screen.queryByText(WARNING)).not.toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Two approvers" }));
    expect(screen.getByText(WARNING)).toBeInTheDocument();
  });

  it("does not warn when the number of approvers is not known", async () => {
    mockApi();
    renderDialog(null);

    expect(await screen.findByRole("radio", { name: "Two approvers, each with a code" })).toBeChecked();
    expect(screen.queryByText(WARNING)).not.toBeInTheDocument();
  });

  it("closes without an error when nothing changed on the server", async () => {
    mockApi(async () => {
      throw new ApiError(409, "no_change");
    });
    const { user, onOpenChange } = renderDialog();

    await user.click(await screen.findByRole("radio", { name: "Two approvers" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows an API error and stays open", async () => {
    mockApi(async () => {
      throw new ApiError(403, "forbidden");
    });
    const { user, onOpenChange } = renderDialog();

    await user.click(await screen.findByRole("radio", { name: "Two approvers" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("shows an error when the policy cannot be read", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    renderDialog();

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  });
});
