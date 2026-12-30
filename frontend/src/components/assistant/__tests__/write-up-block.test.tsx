import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { WriteUpBlock } from "@/components/assistant/write-up-block";
import { formatTime } from "@/components/profile/profile-page";
import type { WriteUp } from "@/lib/assistant/api";

function writeUp(extra: Partial<WriteUp> = {}): WriteUp {
  return {
    id: "w1",
    state: "done",
    reason: null,
    attempt: 1,
    started_at: "2026-12-13T10:20:00Z",
    finished_at: "2026-12-13T10:23:00Z",
    entry_id: null,
    entry_title: null,
    entry_version: null,
    input_tokens: 900,
    output_tokens: 120,
    cost_microusd: 4200,
    ...extra,
  };
}

const WRITTEN = { entry_id: "e1", entry_title: "Logs filled the disk", entry_version: 2 };

describe("WriteUpBlock", () => {
  it.each<[Partial<WriteUp>, string]>([
    [{ state: "running", finished_at: null }, "Writing down what fixed this…"],
    [{ state: "done", ...WRITTEN }, "Wrote a resolution: Logs filled the disk"],
    [{ state: "done", entry_version: 2 }, "Wrote a resolution"],
    [{ state: "nothing_written" }, "Nothing worth keeping was found."],
    [{ state: "stopped" }, "Stopped for your message. It comes again later."],
    [{ state: "failed", reason: "timeout" }, "The write-up failed. It is tried once more."],
    [{ state: "failed", reason: "timeout", attempt: 2 }, "The write-up failed."],
    [{ state: "skipped", reason: "token_budget" }, "No write-up: the token budget is used up"],
    [{ state: "skipped", reason: "profile_deleted" }, "No write-up: the agent profile was deleted"],
    [{ state: "skipped", reason: "person_disabled" }, "No write-up: the person's account is disabled"],
    [{ state: "skipped", reason: "backend_unavailable" }, "No write-up: the agent cannot run now"],
    [{ state: "skipped", reason: "no_model" }, "No write-up: the profile has no model"],
  ])("says how it stands in one folded line (%#)", (extra, line) => {
    render(<WriteUpBlock writeUp={writeUp(extra)} />);
    expect(screen.getByTestId("write-up").textContent).toBe(line);
    expect(screen.getByRole("button")).toHaveAttribute("aria-expanded", "false");
  });

  it("links the entry it wrote, and nothing without one", () => {
    const { rerender } = render(<WriteUpBlock writeUp={writeUp(WRITTEN)} />);
    expect(screen.getByRole("link", { name: "Logs filled the disk" })).toHaveAttribute("href", "/knowledge-base/e1");
    rerender(<WriteUpBlock writeUp={writeUp()} />);
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("shows when it ran, the version, the tokens and the cost once open", async () => {
    render(<WriteUpBlock writeUp={writeUp(WRITTEN)} />);
    await userEvent.click(screen.getByRole("button"));
    expect(screen.getByRole("button")).toHaveAttribute("aria-expanded", "true");
    const details = screen.getByTestId("write-up-details");
    expect(details).toHaveTextContent(formatTime("2026-12-13T10:20:00Z"));
    expect(details).toHaveTextContent(formatTime("2026-12-13T10:23:00Z"));
    expect(details).toHaveTextContent("Version 2");
    expect(details).toHaveTextContent("900 in · 120 out · $0.0042");
    expect(details).not.toHaveTextContent("Reason");
  });

  it("leaves out what a running one does not have yet", async () => {
    render(<WriteUpBlock writeUp={writeUp({ state: "running", finished_at: null, cost_microusd: null })} />);
    await userEvent.click(screen.getByRole("button"));
    const details = screen.getByTestId("write-up-details");
    expect(details).toHaveTextContent(`Started ${formatTime("2026-12-13T10:20:00Z")}`);
    expect(details).toHaveTextContent("900 in · 120 out");
    expect(details).not.toHaveTextContent("$");
    expect(details).not.toHaveTextContent("Version");
  });

  it("shows the reason of a failure once open", async () => {
    render(<WriteUpBlock writeUp={writeUp({ state: "failed", reason: "gateway_unavailable" })} />);
    expect(screen.queryByText("gateway_unavailable")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button"));
    expect(screen.getByText("gateway_unavailable")).toBeInTheDocument();
  });
});
