import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ExportMenu } from "@/components/audit/export-menu";
import type { ExportKey } from "@/lib/audit/api";

const api = vi.hoisted(() => ({ readExportKey: vi.fn<() => Promise<ExportKey>>() }));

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
