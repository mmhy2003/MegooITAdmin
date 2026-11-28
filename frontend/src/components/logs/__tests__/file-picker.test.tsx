import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { type Allowlist, FilePicker } from "@/components/logs/file-picker";
import { apiFetch } from "@/lib/api";
import { type FilesListing, readFiles } from "@/lib/logs/listing";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");
vi.mock("@/lib/logs/listing", async (orig) => ({
  ...(await orig<typeof import("@/lib/logs/listing")>()),
  readFiles: vi.fn(),
}));

const WEB_01 = { id: "s-web-01", name: "web-01" };
const DB_01 = { id: "s-db-01", name: "db-01" };
const GROUP = { id: "g1", name: "Production" };
const ALLOWLIST_PATH = "/server-groups/g1/log-allowlist";

const pattern = (id: string, text: string) => ({ id, pattern: text, created_at: "2026-11-01T00:00:00Z" });
let allowlist: Allowlist;

const FILES = ["/var/log/nginx/error.log", "/var/log/nginx/access.log", "/var/log/syslog"];
const ok = (files = FILES, truncated = false): FilesListing => ({ status: "ok", files, truncated });

/** Holds the path and the patterns, as the source dialog does. */
function Harness({ server, onPath, isHeld = () => false }: {
  server: { id: string; name: string };
  onPath: (path: string) => void;
  isHeld?: (path: string) => boolean;
}) {
  const [path, setPath] = useState("");
  const [held, setHeld] = useState<Allowlist | null>(null);
  return (
    <FilePicker server={server} group={GROUP} path={path} invalid={false} allowlist={held} onAllowlist={setHeld}
      isHeld={isHeld} onPath={(next) => {
        onPath(next);
        setPath(next);
      }} />
  );
}

function renderPicker(isHeld?: (path: string) => boolean) {
  const onPath = vi.fn();
  const view = render(<Harness server={WEB_01} onPath={onPath} isHeld={isHeld} />);
  return { onPath, view, user: userEvent.setup(), field: screen.getByRole("combobox", { name: "Path" }) };
}

const options = () => within(screen.getByRole("listbox", { name: "Path" })).getAllByRole("option");
const names = () => options().map((o) => o.querySelector(".font-mono")?.textContent);
const allowlistReads = () => vi.mocked(apiFetch).mock.calls.filter(([p]) => p === ALLOWLIST_PATH).length;

beforeEach(() => {
  allowlist = { can_manage: true, patterns: [pattern("p1", "/var/log/nginx/*.log"), pattern("p2", "/var/log/syslog")] };
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === ALLOWLIST_PATH) return allowlist;
    throw new Error(`unexpected ${path}`);
  });
  vi.mocked(readFiles).mockReset();
  vi.mocked(readFiles).mockResolvedValue(ok());
});

describe("FilePicker", () => {
  it("says it is reading the files once the patterns are read", async () => {
    vi.mocked(readFiles).mockReturnValue(new Promise(() => {}));
    const { field } = renderPicker();
    expect(field).toHaveAttribute("placeholder", "/var/log/syslog");
    expect(await screen.findByText("Reading the files of web-01…")).toBeInTheDocument();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(readFiles).toHaveBeenCalledWith("s-web-01");
  });

  it("lists the files, with the patterns below", async () => {
    renderPicker();
    await screen.findByRole("listbox", { name: "Path" });
    expect(names()).toEqual(["/var/log/nginx/access.log", "/var/log/nginx/error.log", "/var/log/syslog"]);
    expect(screen.getByText("3 of 3 files")).toBeInTheDocument();
    const list = within(screen.getByRole("list", { name: "Patterns of Production" }));
    expect(list.getAllByRole("listitem").map((i) => i.textContent)).toEqual(["/var/log/nginx/*.log", "/var/log/syslog"]);
    // With a list, the patterns without a wildcard are not offered as chips.
    expect(screen.queryByRole("button", { name: "/var/log/syslog" })).not.toBeInTheDocument();
  });

  it("narrows the list as the person types", async () => {
    const { user, field } = renderPicker();
    await screen.findByRole("listbox", { name: "Path" });
    await user.type(field, "error");
    expect(names()).toEqual(["/var/log/nginx/error.log"]);
    expect(screen.getByText("1 of 3 files")).toBeInTheDocument();
  });

  it("fills the path with the clicked file", async () => {
    const { user, field, onPath } = renderPicker();
    await screen.findByRole("listbox", { name: "Path" });
    await user.click(options()[2]);
    expect(onPath).toHaveBeenLastCalledWith("/var/log/syslog");
    expect(field).toHaveValue("/var/log/syslog");
  });

  it("shows a file the view holds as in the view, and does not pick it", async () => {
    const { user, onPath } = renderPicker((p) => p === "/var/log/syslog");
    await screen.findByRole("listbox", { name: "Path" });
    const syslog = options()[2];
    expect(within(syslog).getByText("In the view")).toBeInTheDocument();
    expect(syslog).toHaveAttribute("aria-disabled", "true");
    expect(options()[0]).not.toHaveAttribute("aria-disabled");
    await user.click(syslog);
    expect(onPath).not.toHaveBeenCalled();
  });

  it("says when the list is cut", async () => {
    vi.mocked(readFiles).mockResolvedValue(ok(FILES, true));
    renderPicker();
    expect(
      await screen.findByText("3 of the first 500. web-01 has more: type the path of one that is not listed."),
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
  ] as const)("says why the listing failed (%s), and offers the patterns without a wildcard", async (status, words) => {
    vi.mocked(readFiles).mockResolvedValue({ status, files: [], truncated: false });
    const { user, field, onPath } = renderPicker();
    expect(await screen.findByText(`${words} You can still type a path.`)).toBeInTheDocument();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    await user.type(field, "/var/log/s");
    expect(screen.queryByRole("button", { name: "/var/log/nginx/*.log" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "/var/log/syslog" }));
    expect(onPath).toHaveBeenLastCalledWith("/var/log/syslog");
  });

  it("says when the files could not be read, and offers the patterns without a wildcard", async () => {
    vi.mocked(readFiles).mockRejectedValue(new Error("boom"));
    const { user, field } = renderPicker();
    expect(await screen.findByText("The files of web-01 could not be read. You can still type a path.")).toBeInTheDocument();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    await user.type(field, "/var/log/s");
    expect(screen.getByRole("button", { name: "/var/log/syslog" })).toBeInTheDocument();
  });

  it("reads no files when the group has no patterns", async () => {
    allowlist = { can_manage: true, patterns: [] };
    renderPicker();
    expect(await screen.findByText("This group has no patterns yet.")).toBeInTheDocument();
    expect(readFiles).not.toHaveBeenCalled();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(screen.queryByText(/Reading the files/)).not.toBeInTheDocument();
  });

  it("says when the patterns could not be read", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new Error("boom"));
    renderPicker();
    expect(await screen.findByText("The group's patterns could not be read.")).toBeInTheDocument();
    expect(readFiles).not.toHaveBeenCalled();
  });

  it("reads the patterns and the files again after Manage patterns closes", async () => {
    const { user } = renderPicker();
    await screen.findByRole("listbox", { name: "Path" });
    expect(allowlistReads()).toBe(1);
    expect(readFiles).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "Manage patterns" }));
    expect(await screen.findByRole("heading", { name: "Log file patterns of Production" })).toBeInTheDocument();
    allowlist = { ...allowlist, patterns: [...allowlist.patterns, pattern("p3", "/var/log/auth.log")] };
    vi.mocked(readFiles).mockResolvedValue(ok([...FILES, "/var/log/auth.log"]));
    await user.keyboard("{Escape}");

    await waitFor(() => expect(names()).toContain("/var/log/auth.log"));
    // One read when the picker opened, one by the patterns dialog, one after it closed.
    expect(allowlistReads()).toBe(3);
    expect(readFiles).toHaveBeenCalledTimes(2);
    expect(within(screen.getByRole("list", { name: "Patterns of Production" })).getAllByRole("listitem")).toHaveLength(3);
  });

  it("drops a late answer for a server that is no longer chosen", async () => {
    let first: (listing: FilesListing) => void = () => {};
    vi.mocked(readFiles).mockImplementation((serverId) =>
      serverId === WEB_01.id
        ? new Promise((resolve) => (first = resolve))
        : Promise.resolve(ok(["/var/log/postgresql/main.log"])),
    );
    const { view } = renderPicker();
    await waitFor(() => expect(readFiles).toHaveBeenCalledWith(WEB_01.id));
    view.rerender(<Harness server={DB_01} onPath={vi.fn()} />);
    await screen.findByRole("listbox", { name: "Path" });
    first(ok());
    await Promise.resolve();
    expect(names()).toEqual(["/var/log/postgresql/main.log"]);
    expect(screen.getByText("1 of 1 files")).toBeInTheDocument();
  });
});
