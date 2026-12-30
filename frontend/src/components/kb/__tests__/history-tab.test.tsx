import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { HistoryTab } from "@/components/kb/history-tab";
import { ApiError, apiFetch } from "@/lib/api";
import type { KbEntryDetail, KbVersion, KbVersionDetail } from "@/lib/kb/api";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));

function version(number: number, over: Partial<KbVersion> = {}): KbVersion {
  return {
    number,
    title: "Nginx restarts",
    tags: [],
    servers: [],
    author_type: "human",
    author_name: "Ada",
    created_at: "2026-11-05T10:00:00Z",
    redacted: 0,
    masked: 0,
    restored_from: null,
    verified_at: "2026-11-05T10:00:00Z",
    verified_by_name: "Ada",
    ...over,
  };
}

const VERSIONS = [
  version(3, { restored_from: 1, author_name: "Grace", verified_by_name: "Grace" }),
  version(2, { author_type: "agent", author_name: "Claude Code session", verified_at: null, verified_by_name: null }),
  version(1),
];
const BODIES: Record<number, string> = { 1: "reload\nok", 2: "restart\nok", 3: "reload\nok" };

const ENTRY = { id: "e1", title: "Nginx restarts", current_version: 3, can_manage: true } as KbEntryDetail;

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(async (path: string) => {
    if (path === "/kb/entries/e1/versions") return VERSIONS;
    const match = /^\/kb\/entries\/e1\/versions\/(\d+)$/.exec(path);
    if (match) {
      const number = Number(match[1]);
      return { ...VERSIONS.find((v) => v.number === number), body: BODIES[number] } as KbVersionDetail;
    }
    if (path === "/kb/entries/e1/restore") return { ...ENTRY, current_version: 4 };
    throw new Error(`unexpected ${path}`);
  });
}

function row(number: number): HTMLElement {
  return screen.getByRole("listitem", { name: `Version ${number}` });
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  mockApi();
});

describe("HistoryTab", () => {
  it("lists each version with its author, date, state and the version it restored", async () => {
    render(<HistoryTab entry={ENTRY} onChanged={vi.fn()} />);

    await screen.findByRole("listitem", { name: "Version 3" });
    expect(screen.getAllByRole("listitem").map((item) => item.getAttribute("aria-label"))).toEqual([
      "Version 3",
      "Version 2",
      "Version 1",
    ]);
    expect(row(3)).toHaveTextContent("Grace");
    expect(row(3)).toHaveTextContent("5 Nov 2026");
    expect(row(3)).toHaveTextContent("Verified by Grace");
    expect(row(3)).toHaveTextContent("restored from v1");
    expect(row(2)).toHaveTextContent("Claude Code session");
    expect(row(2)).toHaveTextContent("AI-written, unreviewed");
    expect(row(2)).not.toHaveTextContent("restored from");
    expect(within(row(1)).queryByRole("button", { name: "Compare with previous" })).not.toBeInTheDocument();
  });

  it("marks an agent's version with AI and a person's with neither badge", async () => {
    render(<HistoryTab entry={ENTRY} onChanged={vi.fn()} />);

    await screen.findByRole("listitem", { name: "Version 2" });
    expect(within(row(2)).getByText("AI")).toBeInTheDocument();
    expect(within(row(1)).queryByText("AI")).not.toBeInTheDocument();
    expect(within(row(1)).queryByText("PLATFORM")).not.toBeInTheDocument();
  });

  it("shows a platform version as made by the platform, not as an agent's", async () => {
    const made = version(1, {
      author_type: "platform",
      author_name: "MegooITAdmin",
      verified_at: null,
      verified_by_name: null,
    });
    vi.mocked(apiFetch).mockResolvedValue([made]);
    render(<HistoryTab entry={{ ...ENTRY, current_version: 1 }} onChanged={vi.fn()} />);

    await screen.findByRole("listitem", { name: "Version 1" });
    expect(within(row(1)).getByText("PLATFORM")).toBeInTheDocument();
    expect(row(1)).toHaveTextContent("MegooITAdmin");
    expect(row(1)).toHaveTextContent("Made by the platform");
    expect(row(1)).not.toHaveTextContent("AI-written");
  });

  it("compares a version with the previous one", async () => {
    const user = userEvent.setup();
    render(<HistoryTab entry={ENTRY} onChanged={vi.fn()} />);

    await user.click(within(await screen.findByRole("listitem", { name: "Version 2" })).getByRole("button", {
      name: "Compare with previous",
    }));

    const diff = await within(row(2)).findByTestId("version-diff");
    const lines = Array.from(diff.querySelectorAll("[data-kind]")).map((l) => [l.getAttribute("data-kind"), l.textContent]);
    expect(lines).toEqual([
      ["del", "- reload"],
      ["add", "+ restart"],
      ["same", "  ok"],
    ]);
    expect(apiFetch).toHaveBeenCalledWith("/kb/entries/e1/versions/1");
    expect(apiFetch).toHaveBeenCalledWith("/kb/entries/e1/versions/2");
  });

  it("restores an older version over the current one, then tells the page", async () => {
    const onChanged = vi.fn();
    const user = userEvent.setup();
    render(<HistoryTab entry={ENTRY} onChanged={onChanged} />);

    await screen.findByRole("listitem", { name: "Version 1" });
    expect(within(row(3)).queryByRole("button", { name: "Restore this version" })).not.toBeInTheDocument();
    await user.click(within(row(1)).getByRole("button", { name: "Restore this version" }));

    expect(apiFetch).toHaveBeenCalledWith("/kb/entries/e1/restore", {
      method: "POST",
      body: { version: 1, base_version: 3 },
    });
    expect(onChanged).toHaveBeenCalledOnce();
  });

  it("says when the entry changed before a restore", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/kb/entries/e1/versions") return VERSIONS;
      throw new ApiError(409, "version_conflict");
    });
    const onChanged = vi.fn();
    const user = userEvent.setup();
    render(<HistoryTab entry={ENTRY} onChanged={onChanged} />);

    await user.click(within(await screen.findByRole("listitem", { name: "Version 1" })).getByRole("button", {
      name: "Restore this version",
    }));

    expect(await screen.findByText("This entry changed. Reload to see the new version.")).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("offers a reader no Restore", async () => {
    render(<HistoryTab entry={{ ...ENTRY, can_manage: false }} onChanged={vi.fn()} />);

    await screen.findByRole("listitem", { name: "Version 1" });
    expect(screen.queryByRole("button", { name: "Restore this version" })).not.toBeInTheDocument();
  });
});
