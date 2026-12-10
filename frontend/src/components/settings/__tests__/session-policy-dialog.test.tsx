import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SessionPolicyDialog } from "@/components/settings/session-policy-dialog";
import type { ServerGroup } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import { DEFAULT_POLICY } from "@/lib/terminal/policy";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const STAGING: ServerGroup = {
  id: "g-staging",
  name: "staging",
  description: null,
  created_at: "2026-11-01T00:00:00Z",
  member_count: 0,
  server_count: 0,
  can_manage: true,
  session_policy: DEFAULT_POLICY,
};
const PRODUCTION: ServerGroup = {
  ...STAGING,
  id: "g-production",
  name: "production",
  session_policy: {
    require_reason: true,
    require_second_factor: false,
    hours: { days: [1, 2, 3, 4, 5], from: "08:00", to: "18:00", time_zone: "Africa/Cairo" },
    idle_minutes: 30,
    recording_days: 90,
    file_transfer: false,
    desktop_clipboard: false,
    desktop_drive: false,
  },
};

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function renderDialog(group: ServerGroup) {
  const onSaved = vi.fn();
  const onOpenChange = vi.fn();
  render(<SessionPolicyDialog group={group} open onOpenChange={onOpenChange} onSaved={onSaved} />);
  return { user: userEvent.setup(), onSaved, onOpenChange };
}

function day(name: string) {
  return within(screen.getByRole("group", { name: "Days" })).getByRole("button", { name });
}

describe("SessionPolicyDialog", () => {
  it("shows the group's current policy and the notes", () => {
    renderDialog(PRODUCTION);

    expect(screen.getByRole("heading", { name: "Remote access of production" })).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Require a reason" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "Require an authenticator code" })).not.toBeChecked();
    expect(screen.getByText("A code covers this group for 10 minutes in that browser.")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Limit to allowed hours" })).toBeChecked();
    for (const name of ["Mon", "Tue", "Wed", "Thu", "Fri"]) expect(day(name)).toHaveAttribute("aria-pressed", "true");
    for (const name of ["Sat", "Sun"]) expect(day(name)).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByLabelText("From")).toHaveValue("08:00");
    expect(screen.getByLabelText("To")).toHaveValue("18:00");
    expect(screen.getByRole("combobox", { name: "Time zone" })).toHaveTextContent("Africa/Cairo");
    expect(screen.getByText(/A window that ends before it starts runs overnight/)).toBeInTheDocument();
    expect(screen.getByRole("spinbutton", { name: "Idle timeout (minutes)" })).toHaveValue(30);
    expect(screen.getByRole("spinbutton", { name: "Keep recordings for (days)" })).toHaveValue(90);
    expect(screen.getByText(/Shortening it deletes older recordings within the hour\./)).toBeInTheDocument();
    expect(screen.getByText("Applies to everyone, the Owner too. Changes apply to new sessions.")).toBeInTheDocument();
  });

  it("hides the hours while the switch is off, and saves only when something changed", () => {
    renderDialog(STAGING);

    expect(screen.getByRole("switch", { name: "Limit to allowed hours" })).not.toBeChecked();
    expect(screen.queryByRole("group", { name: "Days" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("From")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  // About 20 typed keys, each re-rendering the dialog: 3.7 s alone, over the 5 s default under a full parallel run.
  const name = "sends the whole policy, with the hours under from and to, and hands back the saved group";
  it(name, { timeout: 15_000 }, async () => {
    const saved = { ...PRODUCTION, session_policy: { ...PRODUCTION.session_policy, require_second_factor: true } };
    vi.mocked(apiFetch).mockResolvedValue(saved);
    const { user, onSaved } = renderDialog(PRODUCTION);

    await user.click(screen.getByRole("switch", { name: "Require an authenticator code" }));
    await user.click(day("Sat"));
    await user.click(day("Mon"));
    await user.clear(screen.getByLabelText("From"));
    await user.type(screen.getByLabelText("From"), "22:00");
    await user.clear(screen.getByLabelText("To"));
    await user.type(screen.getByLabelText("To"), "06:30");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-production/session-policy", {
      method: "PUT",
      body: {
        require_reason: true,
        require_second_factor: true,
        hours: { days: [2, 3, 4, 5, 6], from: "22:00", to: "06:30", time_zone: "Africa/Cairo" },
        idle_minutes: 30,
        recording_days: 90,
        file_transfer: false,
        desktop_clipboard: false,
        desktop_drive: false,
      },
    });
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
  });

  it("sends no hours when the switch is turned off", async () => {
    vi.mocked(apiFetch).mockResolvedValue(STAGING);
    const { user } = renderDialog(PRODUCTION);

    await user.click(screen.getByRole("switch", { name: "Limit to allowed hours" }));
    expect(screen.queryByRole("group", { name: "Days" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-production/session-policy", {
      method: "PUT",
      body: {
        require_reason: true,
        require_second_factor: false,
        hours: null,
        idle_minutes: 30,
        recording_days: 90,
        file_transfer: false,
        desktop_clipboard: false,
        desktop_drive: false,
      },
    });
  });

  it("starts new hours on weekdays in the browser's time zone", async () => {
    vi.mocked(apiFetch).mockResolvedValue(STAGING);
    const { user } = renderDialog(STAGING);
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;

    await user.click(screen.getByRole("switch", { name: "Limit to allowed hours" }));
    expect(screen.getByRole("combobox", { name: "Time zone" })).toHaveTextContent(zone);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-staging/session-policy", {
      method: "PUT",
      body: {
        require_reason: false,
        require_second_factor: false,
        hours: { days: [1, 2, 3, 4, 5], from: "08:00", to: "18:00", time_zone: zone },
        idle_minutes: 15,
        recording_days: 90,
        file_transfer: false,
        desktop_clipboard: false,
        desktop_drive: false,
      },
    });
  });

  it("shows the text of a refusal and keeps the dialog open", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(422, "no_days"));
    const { user, onSaved } = renderDialog(PRODUCTION);

    for (const name of ["Mon", "Tue", "Wed", "Thu", "Fri"]) await user.click(day(name));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Pick at least one day.")).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it.each(["0", "241", ""])("refuses an idle timeout of %j without sending it", async (value) => {
    const { user } = renderDialog(STAGING);
    const idle = screen.getByRole("spinbutton", { name: "Idle timeout (minutes)" });

    await user.clear(idle);
    if (value) await user.type(idle, value);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(screen.getByText("The idle timeout is 1 to 240 minutes.")).toBeInTheDocument();
    expect(idle).toHaveAttribute("aria-invalid", "true");
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("accepts the idle bounds 1 and 240", async () => {
    vi.mocked(apiFetch).mockResolvedValue(STAGING);
    const { user } = renderDialog(STAGING);
    const idle = screen.getByRole("spinbutton", { name: "Idle timeout (minutes)" });

    for (const value of [1, 240]) {
      await user.clear(idle);
      await user.type(idle, String(value));
      await user.click(screen.getByRole("button", { name: "Save" }));
      expect(apiFetch).toHaveBeenLastCalledWith("/server-groups/g-staging/session-policy", {
        method: "PUT",
        body: { ...DEFAULT_POLICY, idle_minutes: value },
      });
    }
  });

  it("sends how long the group keeps its recordings", async () => {
    vi.mocked(apiFetch).mockResolvedValue(STAGING);
    const { user } = renderDialog(STAGING);
    const days = screen.getByRole("spinbutton", { name: "Keep recordings for (days)" });

    await user.clear(days);
    await user.type(days, "30");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-staging/session-policy", {
      method: "PUT",
      body: { ...DEFAULT_POLICY, recording_days: 30 },
    });
  });

  it("switches file transfer on and saves it", async () => {
    vi.mocked(apiFetch).mockResolvedValue(STAGING);
    const { user } = renderDialog(STAGING);
    const files = screen.getByRole("switch", { name: "Allow file transfer" });

    expect(files).not.toBeChecked();
    await user.click(files);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-staging/session-policy", {
      method: "PUT",
      body: { ...DEFAULT_POLICY, file_transfer: true },
    });
  });

  it("says the reason is also asked before stopping a process, a unit or a container", () => {
    renderDialog(STAGING);

    expect(screen.getByRole("switch", { name: "Require a reason" })).toHaveAccessibleDescription(
      "Also asked before End, Kill and STOP of a process, Stop and Disable of a unit, and Stop of a container.",
    );
  });

  it("explains what the switch covers", () => {
    renderDialog(STAGING);

    expect(screen.getByRole("switch", { name: "Allow file transfer" })).toHaveAccessibleDescription(
      "Upload, download, rename, delete and edit in the terminal's Files panel. Every action is recorded with its hash.",
    );
  });

  it("shows the desktop switches off by default, under a Desktops heading", () => {
    renderDialog(STAGING);

    expect(screen.getByText("Desktops")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Clipboard" })).not.toBeChecked();
    expect(screen.getByRole("switch", { name: "Shared drive" })).not.toBeChecked();
    expect(screen.getByRole("switch", { name: "Clipboard" })).toHaveAccessibleDescription(
      "Copy and paste text between the browser and desktops. Each use is audited, without its content.",
    );
    expect(screen.getByRole("switch", { name: "Shared drive" })).toHaveAccessibleDescription(
      "Move files through a drive inside Windows desktops (RDP only). Each file is audited with its SHA-256.",
    );
  });

  it("shows the group's saved desktop switches", () => {
    renderDialog({ ...STAGING, session_policy: { ...DEFAULT_POLICY, desktop_clipboard: true, desktop_drive: true } });

    expect(screen.getByRole("switch", { name: "Clipboard" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "Shared drive" })).toBeChecked();
  });

  it("switches the clipboard and the shared drive on and saves them", async () => {
    vi.mocked(apiFetch).mockResolvedValue(STAGING);
    const { user } = renderDialog(STAGING);

    await user.click(screen.getByRole("switch", { name: "Clipboard" }));
    await user.click(screen.getByRole("switch", { name: "Shared drive" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-staging/session-policy", {
      method: "PUT",
      body: { ...DEFAULT_POLICY, desktop_clipboard: true, desktop_drive: true },
    });
  });

  it("switches the shared drive off and saves only that", async () => {
    vi.mocked(apiFetch).mockResolvedValue(STAGING);
    const both = { ...DEFAULT_POLICY, desktop_clipboard: true, desktop_drive: true };
    const { user } = renderDialog({ ...STAGING, session_policy: both });

    await user.click(screen.getByRole("switch", { name: "Shared drive" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(apiFetch).toHaveBeenCalledWith("/server-groups/g-staging/session-policy", {
      method: "PUT",
      body: { ...both, desktop_drive: false },
    });
  });

  it.each(["0", "3651", ""])("refuses keeping recordings for %j days without sending it", async (value) => {
    const { user } = renderDialog(STAGING);
    const days = screen.getByRole("spinbutton", { name: "Keep recordings for (days)" });

    await user.clear(days);
    if (value) await user.type(days, value);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(screen.getByText("Recordings are kept 1 to 3,650 days.")).toBeInTheDocument();
    expect(days).toHaveAttribute("aria-invalid", "true");
    expect(apiFetch).not.toHaveBeenCalled();
  });
});
