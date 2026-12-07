import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { formatTime } from "@/components/profile/profile-page";
import { UsageDialog } from "@/components/secrets/usage-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { Secret, SecretUse, UsagePage } from "@/lib/secrets";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const SECRET: Secret = {
  id: "sec-1",
  name: "db-password",
  group_id: "g-staging",
  group_name: "staging",
  type: "database_credential",
  description: null,
  env_var: "DB_PASSWORD",
  rotate_by: null,
  value_set_at: "2026-11-01T00:00:00Z",
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  server_ids: ["s-web"],
  last_used_at: "2026-12-01T10:00:00Z",
};
const FIRST: SecretUse = {
  id: "u-1",
  used_at: "2026-12-01T10:00:00Z",
  server_id: "s-web",
  server_name: "web-01",
  tool: "run_command",
};
const REMOVED: SecretUse = {
  id: "u-2",
  used_at: "2026-11-30T09:00:00Z",
  server_id: null,
  server_name: "old-01",
  tool: null,
};
const OLDER: SecretUse = {
  id: "u-3",
  used_at: "2026-11-29T08:00:00Z",
  server_id: "s-web",
  server_name: "web-01",
  tool: "read_file",
};

function answer(pages: Record<string, UsagePage>) {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    const page = pages[path];
    if (!page) throw new Error(`unexpected ${path}`);
    return page;
  });
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function renderDialog() {
  const onGone = vi.fn();
  render(<UsageDialog secret={SECRET} open onOpenChange={vi.fn()} onGone={onGone} />);
  return { onGone, user: userEvent.setup() };
}

function bodyRows() {
  return within(screen.getByRole("table")).getAllByRole("row").slice(1);
}

describe("UsageDialog", () => {
  it("lists the uses and marks a removed server", async () => {
    answer({ "/secrets/sec-1/usage": { items: [FIRST, REMOVED], has_more: false } });
    renderDialog();

    expect(screen.getByRole("heading", { name: "Usage log of db-password" })).toBeInTheDocument();
    expect(await screen.findByText("web-01")).toBeInTheDocument();
    const [first, removed] = bodyRows();
    expect(within(first).getByText(formatTime(FIRST.used_at))).toBeInTheDocument();
    expect(within(first).getByText("run_command")).toBeInTheDocument();
    expect(within(removed).getByText("old-01 (removed)")).toBeInTheDocument();
    expect(within(removed).getByText("—")).toBeInTheDocument();
    expect(screen.getByText("The command and who approved it are in the audit log.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
  });

  it("loads page 2 on More, appends it and drops a row already shown", async () => {
    answer({
      "/secrets/sec-1/usage": { items: [FIRST, REMOVED], has_more: true },
      "/secrets/sec-1/usage?page=2": { items: [REMOVED, OLDER], has_more: false },
    });
    const { user } = renderDialog();

    await user.click(await screen.findByRole("button", { name: "More" }));

    expect(await screen.findByText("read_file")).toBeInTheDocument();
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets/sec-1/usage?page=2");
    expect(bodyRows()).toHaveLength(3);
    expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
  });

  it("says when the secret is not used yet", async () => {
    answer({ "/secrets/sec-1/usage": { items: [], has_more: false } });
    renderDialog();

    expect(await screen.findByText("Not used yet.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("calls onGone when the secret no longer exists", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(404, "not_found"));
    const { onGone } = renderDialog();

    await vi.waitFor(() => expect(onGone).toHaveBeenCalledTimes(1));
  });

  it("says why the log could not be read", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(403, "forbidden"));
    renderDialog();

    expect(await screen.findByText("You do not have the rights to do this.")).toBeInTheDocument();
  });
});
