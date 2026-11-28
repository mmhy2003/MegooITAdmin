import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { UnitPicker } from "@/components/logs/unit-picker";
import { type ListedUnit, readUnits, type UnitsListing } from "@/lib/logs/listing";

vi.mock("@/lib/logs/listing", async (orig) => ({
  ...(await orig<typeof import("@/lib/logs/listing")>()),
  readUnits: vi.fn(),
}));

const WEB_01 = { id: "s-web-01", name: "web-01" };
const DB_01 = { id: "s-db-01", name: "db-01" };

const UNITS: ListedUnit[] = [
  { unit: "cron.service", description: "Regular background program processing daemon", state: "running" },
  { unit: "nginx.service", description: "A high performance web server", state: "failed" },
  { unit: "ssh.service", description: "OpenBSD Secure Shell server", state: "running" },
  { unit: "systemd-tmpfiles-clean.service", description: "Cleanup of Temporary Directories", state: "inactive" },
];

const ok = (units = UNITS, truncated = false): UnitsListing => ({ status: "ok", units, truncated });

/** Holds the field's value, as the source dialog does. */
function Harness({ server, onUnit }: { server: { id: string; name: string } | null; onUnit: (u: string) => void }) {
  const [unit, setUnit] = useState("");
  return (
    <UnitPicker id="unit" server={server} unit={unit} invalid={false} onUnit={(next) => {
      onUnit(next);
      setUnit(next);
    }} />
  );
}

function renderPicker(server: { id: string; name: string } | null = WEB_01) {
  const onUnit = vi.fn();
  const view = render(<Harness server={server} onUnit={onUnit} />);
  return { onUnit, view, user: userEvent.setup(), field: screen.getByRole("combobox", { name: "Unit" }) };
}

const options = () => within(screen.getByRole("listbox", { name: "Unit" })).getAllByRole("option");
const names = () => options().map((o) => o.querySelector(".font-mono")?.textContent);

beforeEach(() => {
  vi.mocked(readUnits).mockReset();
  vi.mocked(readUnits).mockResolvedValue(ok());
});

describe("UnitPicker", () => {
  it("is the field alone without a server", () => {
    const { field } = renderPicker(null);
    expect(field).toHaveAttribute("placeholder", "Every unit");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(readUnits).not.toHaveBeenCalled();
  });

  it("says it is reading the units", () => {
    vi.mocked(readUnits).mockReturnValue(new Promise(() => {}));
    renderPicker();
    expect(screen.getByText("Reading the units of web-01…")).toBeInTheDocument();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(readUnits).toHaveBeenCalledWith("s-web-01");
  });

  it("lists the services with their state", async () => {
    renderPicker();
    await screen.findByRole("listbox", { name: "Unit" });
    expect(names()).toEqual(["cron.service", "nginx.service", "ssh.service", "systemd-tmpfiles-clean.service"]);
    expect(within(options()[1]).getByText("A high performance web server")).toBeInTheDocument();
    const nginx = within(options()[1]).getByText("failed");
    expect(nginx).toHaveClass("text-pink-ink");
    expect(within(options()[2]).getByText("running")).toHaveClass("text-green-ink");
    expect(within(options()[3]).getByText("inactive")).toHaveClass("text-muted-foreground");
    expect(screen.getByText("4 of 4 services")).toBeInTheDocument();
    expect(options().every((o) => !o.hasAttribute("aria-disabled"))).toBe(true);
  });

  it("narrows the list by name as the person types", async () => {
    const { user, field } = renderPicker();
    await screen.findByRole("listbox", { name: "Unit" });
    // "ng" alone also finds cron.service by its description ("processing").
    await user.type(field, "ngi");
    expect(names()).toEqual(["nginx.service"]);
    expect(screen.getByText("1 of 4 services")).toBeInTheDocument();
  });

  it("finds a service by its description", async () => {
    const { user, field } = renderPicker();
    await screen.findByRole("listbox", { name: "Unit" });
    await user.type(field, "secure");
    expect(names()).toEqual(["ssh.service"]);
  });

  it("fills the field with the clicked service", async () => {
    const { user, field, onUnit } = renderPicker();
    await screen.findByRole("listbox", { name: "Unit" });
    await user.click(screen.getByText("ssh.service"));
    expect(onUnit).toHaveBeenLastCalledWith("ssh.service");
    expect(field).toHaveValue("ssh.service");
  });

  it("says when nothing matches", async () => {
    const { user, field } = renderPicker();
    await screen.findByRole("listbox", { name: "Unit" });
    await user.type(field, "zzz");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(screen.getByText("0 of 4 services")).toBeInTheDocument();
  });

  it("says when the list is cut", async () => {
    vi.mocked(readUnits).mockResolvedValue(ok(UNITS, true));
    renderPicker();
    expect(
      await screen.findByText("4 of the first 1,000. web-01 has more: type the name of one that is not listed."),
    ).toBeInTheDocument();
  });

  it.each([
    ["host_key_not_pinned", "The server's host key is not pinned yet."],
    ["host_key_changed", "The server's host key has changed. An Admin must review it."],
    ["unreachable", "The server is not answering."],
    ["key_refused", "The server refused the platform's key."],
    ["ssh_error", "The SSH connection failed."],
    ["timeout", "The server took too long to list them."],
    ["not_available", "The server lacks systemctl or timeout, so nothing can be listed."],
    ["failed", "The server could not list them."],
    ["worker_unavailable", "The logs worker is not answering."],
  ] as const)("says why the listing failed (%s) and that a name can still be typed", async (status, words) => {
    vi.mocked(readUnits).mockResolvedValue({ status, units: [], truncated: false });
    const { user, field, onUnit } = renderPicker();
    expect(await screen.findByText(`${words} You can still type a unit name.`)).toBeInTheDocument();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    await user.type(field, "cron.service");
    expect(onUnit).toHaveBeenLastCalledWith("cron.service");
  });

  it("says when the units could not be read", async () => {
    vi.mocked(readUnits).mockRejectedValue(new Error("boom"));
    renderPicker();
    expect(await screen.findByText("The units of web-01 could not be read.")).toBeInTheDocument();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("drops a late answer for a server that is no longer chosen", async () => {
    let first: (listing: UnitsListing) => void = () => {};
    vi.mocked(readUnits).mockImplementation((serverId) =>
      serverId === WEB_01.id
        ? new Promise((resolve) => (first = resolve))
        : Promise.resolve(ok([{ unit: "postgresql.service", description: "PostgreSQL", state: "running" }])),
    );
    const { view } = renderPicker();
    view.rerender(<Harness server={DB_01} onUnit={vi.fn()} />);
    await screen.findByRole("listbox", { name: "Unit" });
    first(ok());
    await Promise.resolve();
    expect(names()).toEqual(["postgresql.service"]);
    expect(screen.getByText("1 of 1 services")).toBeInTheDocument();
  });
});
