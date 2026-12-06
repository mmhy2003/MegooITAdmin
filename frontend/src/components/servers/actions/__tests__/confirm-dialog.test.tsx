import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ComponentProps } from "react";
import { describe, expect, it, vi } from "vitest";
import { ConfirmDialog } from "@/components/servers/actions/confirm-dialog";
import { ApiError } from "@/lib/api";
import type { ActionDone } from "@/lib/workloads";

const DONE: ActionDone = { name: "ssh.service", verb: "stop", at: "2026-12-05T14:03:10Z" };

type Props = ComponentProps<typeof ConfirmDialog>;

function props(over: Partial<Props> = {}): Props {
  return {
    open: true,
    onOpenChange: vi.fn(),
    title: "Stop ssh.service?",
    what: "systemd stops the unit and its processes.",
    button: "Stop",
    destructive: false,
    reasonRequired: false,
    facts: [
      { label: "State", value: "active (running)" },
      { label: "Starts at boot", value: "Yes" },
    ],
    targetName: "ssh.service",
    send: vi.fn().mockResolvedValue(DONE),
    onDone: vi.fn(),
    ...over,
  };
}

function reasonBox() {
  return screen.getByRole("textbox", { name: /Reason/ });
}

describe("ConfirmDialog", () => {
  it("shows the title, what the verb does, the facts, an optional reason and the button", () => {
    render(<ConfirmDialog {...props()} />);
    expect(screen.getByRole("heading", { name: "Stop ssh.service?" })).toBeInTheDocument();
    expect(screen.getByText("systemd stops the unit and its processes.")).toBeInTheDocument();
    const terms = screen.getAllByRole("term").map((t) => t.textContent);
    const values = screen.getAllByRole("definition").map((d) => d.textContent);
    expect(terms).toEqual(["State", "Starts at boot"]);
    expect(values).toEqual(["active (running)", "Yes"]);
    expect(screen.getByLabelText("Reason (optional)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  it("keeps the button disabled until a reason is typed when one is required", async () => {
    const user = userEvent.setup();
    render(<ConfirmDialog {...props({ reasonRequired: true })} />);
    expect(screen.getByLabelText("Reason (required)")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "Stop" });
    expect(button).toBeDisabled();
    await user.type(reasonBox(), "   ");
    expect(button).toBeDisabled();
    await user.type(reasonBox(), "patching");
    expect(button).toBeEnabled();
  });

  it("refuses a reason longer than 500 characters", async () => {
    const user = userEvent.setup();
    render(<ConfirmDialog {...props()} />);
    await user.click(reasonBox());
    await user.paste("x".repeat(501));
    expect(screen.getByText("At most 500 characters.")).toBeInTheDocument();
    expect(screen.getByText("501 / 500")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop" })).toBeDisabled();
  });

  it("sends the trimmed reason, then closes and hands over what was done", async () => {
    const user = userEvent.setup();
    const p = props();
    const calls: string[] = [];
    vi.mocked(p.onOpenChange).mockImplementation(() => calls.push("close"));
    vi.mocked(p.onDone).mockImplementation(() => calls.push("done"));
    render(<ConfirmDialog {...p} />);
    await user.type(reasonBox(), "  reason text  ");
    await user.click(screen.getByRole("button", { name: "Stop" }));
    expect(p.send).toHaveBeenCalledWith("reason text");
    expect(p.onOpenChange).toHaveBeenCalledWith(false);
    expect(p.onDone).toHaveBeenCalledWith(DONE);
    expect(calls).toEqual(["close", "done"]);
  });

  it("sends null when no reason was typed", async () => {
    const user = userEvent.setup();
    const p = props();
    render(<ConfirmDialog {...p} />);
    await user.type(reasonBox(), "   ");
    await user.click(screen.getByRole("button", { name: "Stop" }));
    expect(p.send).toHaveBeenCalledWith(null);
  });

  it("shows a protected member's refusal, stays open and lets the person try again", async () => {
    const user = userEvent.setup();
    const member = { name: "sshd", pid: 812, protection: "sshd" };
    const p = props({
      send: vi.fn().mockRejectedValue(new ApiError(409, "protected", { detail: "protected", member })),
    });
    render(<ConfirmDialog {...p} />);
    await user.click(screen.getByRole("button", { name: "Stop" }));
    expect(
      await screen.findByText("ssh.service runs sshd (PID 812), a protected process. Nothing was sent."),
    ).toBeInTheDocument();
    expect(p.onOpenChange).not.toHaveBeenCalled();
    expect(p.onDone).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  it("says a timed-out action may still finish", async () => {
    const user = userEvent.setup();
    render(<ConfirmDialog {...props({ send: vi.fn().mockRejectedValue(new ApiError(504, "timeout")) })} />);
    await user.click(screen.getByRole("button", { name: "Stop" }));
    expect(await screen.findByText(/The action may still finish/)).toBeInTheDocument();
  });

  it("shows a general message when the request did not reach the backend", async () => {
    const user = userEvent.setup();
    render(<ConfirmDialog {...props({ send: vi.fn().mockRejectedValue(new TypeError("Failed to fetch")) })} />);
    await user.click(screen.getByRole("button", { name: "Stop" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  it("shows no earlier reason or refusal when it opens again for another target", async () => {
    const user = userEvent.setup();
    const send = vi.fn().mockRejectedValue(new ApiError(409, "protected", { detail: "protected" }));
    function Harness() {
      const [open, setOpen] = useState(true);
      const [target, setTarget] = useState("ssh.service");
      return (
        <>
          <button type="button" onClick={() => setTarget("cron.service")}>
            other
          </button>
          <button type="button" onClick={() => setOpen(true)}>
            reopen
          </button>
          <ConfirmDialog
            {...props({ send, title: `Stop ${target}?`, targetName: target })}
            open={open}
            onOpenChange={setOpen}
          />
        </>
      );
    }
    render(<Harness />);
    await user.type(reasonBox(), "first");
    await user.click(screen.getByRole("button", { name: "Stop" }));
    expect(await screen.findByText("ssh.service runs a protected process. Nothing was sent.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "other" }));
    await user.click(screen.getByRole("button", { name: "reopen" }));
    expect(screen.getByRole("heading", { name: "Stop cron.service?" })).toBeInTheDocument();
    expect(reasonBox()).toHaveValue("");
    expect(screen.queryByText(/a protected process/)).not.toBeInTheDocument();
  });

  it("uses the destructive button when the verb is destructive", () => {
    const { rerender } = render(<ConfirmDialog {...props()} />);
    expect(screen.getByRole("button", { name: "Stop" })).toHaveAttribute("data-variant", "default");
    rerender(<ConfirmDialog {...props({ destructive: true })} />);
    expect(screen.getByRole("button", { name: "Stop" })).toHaveAttribute("data-variant", "destructive");
  });
});
