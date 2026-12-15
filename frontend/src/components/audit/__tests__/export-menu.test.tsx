import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ExportMenu } from "@/components/audit/export-menu";
import type { AuditOptions, ExportKey } from "@/lib/audit/api";

const api = vi.hoisted(() => ({
  readExportKey: vi.fn<() => Promise<ExportKey>>(),
  exportEvents: vi.fn<(q: URLSearchParams) => Promise<{ blob: Blob; name: string }>>(),
  readOptions: vi.fn<() => Promise<AuditOptions>>(() => new Promise(() => {})),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));
vi.mock("@/lib/save-blob");

const KEY: ExportKey = {
  id: "k1",
  algorithm: "ed25519",
  fingerprint: "SHA256:abc123",
  public_key_pem: "-----BEGIN PUBLIC KEY-----\nMCow\n-----END PUBLIC KEY-----\n",
  created_at: "2026-12-01T12:00:00Z",
};

describe("ExportMenu", () => {
  it("offers exporting, verifying and the signing key, in that order", async () => {
    const user = userEvent.setup();
    render(<ExportMenu query={() => new URLSearchParams()} />);
    await user.click(screen.getByRole("button", { name: "Export" }));
    const items = within(screen.getByRole("menu")).getAllByRole("menuitem");
    expect(items.map((i) => i.textContent)).toEqual(["Export these events…", "Verify an export…", "Signing key…"]);
  });

  it("opens the Export dialog with the menu's query", async () => {
    const user = userEvent.setup();
    api.exportEvents.mockResolvedValue({ blob: new Blob(["zip"]), name: "audit-export.zip" });
    render(<ExportMenu query={() => new URLSearchParams("actor_type=human")} />);
    await user.click(screen.getByRole("button", { name: "Export" }));
    await user.click(screen.getByRole("menuitem", { name: "Export these events…" }));
    const dialog = await screen.findByRole("dialog", { name: "Export these events" });
    await user.click(within(dialog).getByRole("button", { name: "Export" }));
    expect(api.exportEvents.mock.calls[0][0].toString()).toBe("actor_type=human");
  });

  it("opens the Verify dialog", async () => {
    const user = userEvent.setup();
    render(<ExportMenu query={() => new URLSearchParams()} />);
    await user.click(screen.getByRole("button", { name: "Export" }));
    await user.click(screen.getByRole("menuitem", { name: "Verify an export…" }));
    const dialog = await screen.findByRole("dialog", { name: "Verify an export" });
    expect(within(dialog).getByLabelText("Export package")).toBeInTheDocument();
  });

  it("opens the signing key", async () => {
    const user = userEvent.setup();
    api.readExportKey.mockResolvedValue(KEY);
    render(<ExportMenu query={() => new URLSearchParams()} />);
    await user.click(screen.getByRole("button", { name: "Export" }));
    await user.click(screen.getByRole("menuitem", { name: "Signing key…" }));
    expect(await screen.findByText("SHA256:abc123")).toBeInTheDocument();
    expect(api.readExportKey).toHaveBeenCalledTimes(1);
  });
});
