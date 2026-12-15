import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { VerifyExportDialog } from "@/components/audit/verify-export-dialog";
import { ApiError } from "@/lib/api";
import type { AuditOptions, ExportCheck, ExportManifest, VerifyResult } from "@/lib/audit/api";
import { messageFor } from "@/lib/auth/messages";

const api = vi.hoisted(() => ({
  verifyExport: vi.fn<(file: Blob) => Promise<VerifyResult>>(),
  readOptions: vi.fn<() => Promise<AuditOptions>>(),
}));

vi.mock("@/lib/audit/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/audit/api")>()),
  ...api,
}));

const OPTIONS: AuditOptions = {
  people: [{ id: "p1", name: "Dana Admin" }],
  profiles: [],
  models: [],
  systems: [],
  categories: [],
  actions: [],
  servers: [{ id: "s1", name: "web-01", group_id: "g1" }],
  groups: [{ id: "g1", name: "Production" }],
  tags: [],
};

const NAMES: [ExportCheck["name"], string][] = [
  ["signature", "Signature"],
  ["file", "Events file"],
  ["count", "Number of events"],
  ["range", "First and last event"],
  ["hashes", "Every event's hash"],
];

const MANIFEST: ExportManifest = {
  export_id: "0a1b2c3d-0000-0000-0000-000000000000",
  exported_at: "2026-12-15T12:00:00.000Z",
  exported_by: { id: "u1", name: "Avery Auditor" },
  reason: "Quarterly review",
  filters: { actor_type: "agent", since: "2026-12-01T00:00:00.000Z" },
  events: { file: "events.jsonl", format: "jsonl", count: 42, sha256: "ab".repeat(32) },
  chain: {
    head: { seq: 120, hash: "h120" },
    first: { seq: 10, hash: "h10" },
    last: { seq: 99, hash: "h99" },
    hashes_sha256: "cd".repeat(32),
  },
  key: { id: "k1", algorithm: "ed25519", fingerprint: "SHA256:abc123" },
};

function result(failed: ExportCheck["name"] | null = null, manifest: Partial<ExportManifest> = {}): VerifyResult {
  return {
    ok: failed === null,
    checks: NAMES.map(([name]) => ({
      name,
      ok: name !== failed,
      detail: name === failed ? `the ${name} check failed` : `the ${name} check passed`,
    })),
    manifest: { ...MANIFEST, ...manifest },
  };
}

const ZIP = new File(["zip"], "audit-export.zip", { type: "application/zip" });

beforeEach(() => {
  api.verifyExport.mockReset().mockResolvedValue(result());
  api.readOptions.mockReset().mockResolvedValue(OPTIONS);
});

async function verify(file: File = ZIP) {
  const user = userEvent.setup();
  render(<VerifyExportDialog open onOpenChange={vi.fn()} />);
  await user.upload(screen.getByLabelText("Export package"), file);
  await user.click(screen.getByRole("button", { name: "Verify" }));
  return user;
}

function checkItem(label: string) {
  return screen.getByText(label).closest("li") as HTMLElement;
}

describe("VerifyExportDialog", () => {
  it("keeps Verify disabled until a package is chosen", () => {
    render(<VerifyExportDialog open onOpenChange={vi.fn()} />);
    expect(screen.getByLabelText("Export package")).toHaveAttribute("accept", ".zip,application/zip");
    expect(screen.getByRole("button", { name: "Verify" })).toBeDisabled();
    expect(api.verifyExport).not.toHaveBeenCalled();
  });

  it("sends the chosen file and shows a pass with five ticks, in order", async () => {
    await verify();
    expect(api.verifyExport).toHaveBeenCalledWith(ZIP);
    expect(await screen.findByText("This export is complete and unchanged.")).toBeInTheDocument();
    const items = within(screen.getByRole("list", { name: "Checks" })).getAllByRole("listitem");
    expect(items.map((i) => within(i).getByText(/^[A-Z]/, { selector: "span" }).textContent))
      .toEqual(NAMES.map(([, label]) => label));
    expect(screen.getAllByRole("img", { name: "Passed" })).toHaveLength(5);
    expect(screen.queryByRole("img", { name: "Failed" })).not.toBeInTheDocument();
    expect(screen.queryByText(/cannot be trusted/)).not.toBeInTheDocument();
  });

  it.each(NAMES)("shows a failed %s check with its cross and detail", async (name, label) => {
    api.verifyExport.mockResolvedValue(result(name));
    await verify();
    expect(await screen.findByText("This export does not match its manifest.")).toBeInTheDocument();
    const item = checkItem(label);
    expect(within(item).getByRole("img", { name: "Failed" })).toBeInTheDocument();
    expect(within(item).getByText(`the ${name} check failed`)).toBeInTheDocument();
    expect(screen.getAllByRole("img", { name: "Passed" })).toHaveLength(4);
  });

  it("warns that a manifest whose signature failed cannot be trusted", async () => {
    api.verifyExport.mockResolvedValue(result("signature"));
    await verify();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The manifest is not signed by this platform's key: what it states below cannot be trusted.",
    );
  });

  it("sums up the manifest", async () => {
    await verify();
    expect(await screen.findByText("Exported by Avery Auditor at 2026-12-15T12:00:00.000Z")).toBeInTheDocument();
    expect(screen.getByText("Quarterly review")).toBeInTheDocument();
    expect(screen.getByText("42 events")).toBeInTheDocument();
    expect(screen.getByText("events #10 to #99, chain head #120")).toBeInTheDocument();
    expect(screen.getByText("actor_type: agent")).toBeInTheDocument();
    expect(screen.getByText("since: 2026-12-01T00:00:00.000Z")).toBeInTheDocument();
  });

  it("names a person, server or group by today's name, and an unknown one by its ID", async () => {
    api.verifyExport.mockResolvedValue(result(null, { filters: { server: "s1", person: "p1", group: "gone" } }));
    await verify();
    expect(await screen.findByText("server: web-01")).toBeInTheDocument();
    expect(screen.getByText("person: Dana Admin")).toBeInTheDocument();
    expect(screen.getByText("group: gone")).toBeInTheDocument();
  });

  it("shows an unknown server ID as the ID", async () => {
    api.verifyExport.mockResolvedValue(result(null, { filters: { server: "s9" } }));
    await verify();
    expect(await screen.findByText("server: s9")).toBeInTheDocument();
  });

  it("renders the manifest's text as text, never as HTML", async () => {
    api.verifyExport.mockResolvedValue(result(null, { reason: "<b>bold</b>" }));
    await verify();
    expect(await screen.findByText("<b>bold</b>")).toBeInTheDocument();
  });

  it.each(["not_an_export", "package_too_large", "forbidden"])("shows the %s refusal", async (detail) => {
    api.verifyExport.mockRejectedValue(new ApiError(422, detail));
    await verify();
    expect(await screen.findByRole("alert")).toHaveTextContent(messageFor(detail));
    expect(screen.queryByRole("list", { name: "Checks" })).not.toBeInTheDocument();
  });

  it("clears the result when another file is chosen", async () => {
    const user = await verify();
    expect(await screen.findByText("This export is complete and unchanged.")).toBeInTheDocument();
    await user.upload(screen.getByLabelText("Export package"), new File(["other"], "other.zip"));
    expect(screen.queryByText("This export is complete and unchanged.")).not.toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Checks" })).not.toBeInTheDocument();
  });
});
