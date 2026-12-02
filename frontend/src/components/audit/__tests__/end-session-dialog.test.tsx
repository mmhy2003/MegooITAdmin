import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EndSessionDialog } from "@/components/audit/end-session-dialog";
import { ApiError, apiFetch } from "@/lib/api";
import type { RemoteSession } from "@/lib/remote-sessions";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const LIVE: RemoteSession = {
  id: "s-live",
  user_id: "u-ada",
  user_name: "Ada Admin",
  server_id: "srv-db",
  server_name: "db-01",
  protocol: "ssh",
  server_group_id: "g-production",
  group_name: "production",
  account: "deploy",
  reason: null,
  source_ip: "10.0.0.5",
  started_at: "2026-11-30T09:00:00Z",
  ended_at: null,
  end_reason: null,
  exit_status: null,
  ended_by_name: null,
  end_note: null,
  recording_state: "live",
  recording_bytes: null,
  recording_until: null,
};

function show(onEnded = vi.fn(), onOpenChange = vi.fn()) {
  render(<EndSessionDialog session={LIVE} open onOpenChange={onOpenChange} onEnded={onEnded} />);
  return { onEnded, onOpenChange };
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

describe("EndSessionDialog", () => {
  it("names the person and the server", () => {
    show();
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Ada Admin");
    expect(dialog).toHaveTextContent("db-01");
  });

  it("ends the session without a reason when none is given", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ closed: true });
    const { onEnded } = show();

    await userEvent.click(screen.getByRole("button", { name: "End session" }));

    await waitFor(() => expect(onEnded).toHaveBeenCalledOnce());
    expect(apiFetch).toHaveBeenCalledWith("/remote-sessions/s-live/terminate", { body: { reason: null } });
  });

  it("sends the trimmed reason", async () => {
    vi.mocked(apiFetch).mockResolvedValue({ closed: true });
    const { onEnded } = show();

    await userEvent.type(screen.getByLabelText("Reason (optional)"), "  Ran a risky command  ");
    await userEvent.click(screen.getByRole("button", { name: "End session" }));

    await waitFor(() => expect(onEnded).toHaveBeenCalledOnce());
    expect(apiFetch).toHaveBeenCalledWith("/remote-sessions/s-live/terminate", {
      body: { reason: "Ran a risky command" },
    });
  });

  it("counts the reason's characters and refuses more than 500", async () => {
    show();
    const reason = screen.getByLabelText("Reason (optional)");
    expect(screen.getByText("0 / 500")).toBeInTheDocument();

    await userEvent.click(reason);
    await userEvent.paste("x".repeat(501));

    expect(screen.getByText("501 / 500")).toBeInTheDocument();
    expect(screen.getByText("At most 500 characters.")).toBeInTheDocument();
    expect(reason).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: "End session" })).toBeDisabled();
  });

  it("says when the session has already ended", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(409, "not_live"));
    const { onEnded } = show();

    await userEvent.click(screen.getByRole("button", { name: "End session" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This session has already ended.");
    expect(onEnded).not.toHaveBeenCalled();
  });

  it("sends nothing on Cancel", async () => {
    const { onOpenChange } = show();

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(apiFetch).not.toHaveBeenCalled();
  });
});
