import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SigningKeyDialog } from "@/components/audit/signing-key-dialog";
import { ApiError } from "@/lib/api";
import type { ExportKey } from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";
import { saveBlob } from "@/lib/save-blob";

const api = vi.hoisted(() => ({ readExportKey: vi.fn<() => Promise<ExportKey>>() }));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));
vi.mock("@/lib/save-blob");

const PEM = "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEA\n-----END PUBLIC KEY-----\n";
const KEY: ExportKey = {
  id: "k1",
  algorithm: "ed25519",
  fingerprint: "SHA256:abc123",
  public_key_pem: PEM,
  created_at: "2026-12-01T12:00:00Z",
};

beforeEach(() => {
  api.readExportKey.mockReset().mockResolvedValue(KEY);
  vi.mocked(saveBlob).mockReset();
});

describe("SigningKeyDialog", () => {
  it("shows the algorithm, the fingerprint and when the key was made", async () => {
    render(<SigningKeyDialog open onOpenChange={vi.fn()} />);
    const fingerprint = await screen.findByText("SHA256:abc123");
    expect(fingerprint).toHaveClass("font-mono");
    expect(screen.getByText("Algorithm Ed25519")).toBeInTheDocument();
    expect(screen.getByText("Made 1 Dec 2026")).toBeInTheDocument();
    expect(screen.getByText(/openssl pkeyutl -verify .* -rawin /)).toBeInTheDocument();
  });

  it("does not read the key while closed", () => {
    render(<SigningKeyDialog open={false} onOpenChange={vi.fn()} />);
    expect(api.readExportKey).not.toHaveBeenCalled();
  });

  it("downloads the public key as a PEM file", async () => {
    const user = userEvent.setup();
    render(<SigningKeyDialog open onOpenChange={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: "Download public key" }));
    expect(saveBlob).toHaveBeenCalledTimes(1);
    const [blob, name] = vi.mocked(saveBlob).mock.calls[0];
    expect(name).toBe("megooitadmin-audit-export-key.pem");
    expect(blob.type).toBe("application/x-pem-file");
    expect(await blob.text()).toBe(PEM);
  });

  it("shows a refusal's message", async () => {
    api.readExportKey.mockRejectedValue(new ApiError(503, "signing_unavailable"));
    render(<SigningKeyDialog open onOpenChange={vi.fn()} />);
    expect(await screen.findByText(messageFor("signing_unavailable"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Download public key" })).not.toBeInTheDocument();
  });
});
