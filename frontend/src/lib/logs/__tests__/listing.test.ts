import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/api";
import { LISTING_REASONS, listingText } from "@/lib/auth/messages";
import { type FilesListing, type ListedUnit, narrow, readFiles, readUnits, type UnitsListing } from "@/lib/logs/listing";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

const unit = (name: string, description = ""): ListedUnit => ({ unit: name, description, state: "running" });
const units = [
  unit("zz-web.service", "Another web thing"),
  unit("nginx.service", "A high performance web server and a reverse proxy server"),
  unit("ssh.service", "OpenBSD Secure Shell server"),
  unit("webhook.service", "Small server for running webhooks"),
];
const texts = (u: ListedUnit) => [u.unit, u.description];
const names = (items: ListedUnit[]) => items.map((u) => u.unit);

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

describe("readUnits and readFiles", () => {
  it("reads a server's units", async () => {
    const listing: UnitsListing = { status: "ok", units: [unit("ssh.service")], truncated: false };
    vi.mocked(apiFetch).mockResolvedValue(listing);
    await expect(readUnits("s1")).resolves.toEqual(listing);
    expect(apiFetch).toHaveBeenCalledWith("/servers/s1/log-units");
  });

  it("reads a server's files", async () => {
    const listing: FilesListing = { status: "timeout", files: [], truncated: false };
    vi.mocked(apiFetch).mockResolvedValue(listing);
    await expect(readFiles("s1")).resolves.toEqual(listing);
    expect(apiFetch).toHaveBeenCalledWith("/servers/s1/log-files");
  });
});

describe("narrow", () => {
  it("keeps every item, by name, for an empty query", () => {
    expect(names(narrow(units, "", texts))).toEqual([
      "nginx.service",
      "ssh.service",
      "webhook.service",
      "zz-web.service",
    ]);
  });

  it("matches without regard to case", () => {
    expect(names(narrow(units, "SSH", texts))).toEqual(["ssh.service"]);
  });

  it("matches descriptions, after the names that start with the query", () => {
    expect(names(narrow(units, "web", texts))).toEqual(["webhook.service", "nginx.service", "zz-web.service"]);
  });

  it("keeps nothing when no text holds the query", () => {
    expect(narrow(units, "zzz", texts)).toEqual([]);
  });

  it("narrows plain strings by themselves", () => {
    expect(narrow(["/var/log/syslog", "/var/log/auth.log"], "LOG", (f) => [f])).toEqual([
      "/var/log/auth.log",
      "/var/log/syslog",
    ]);
  });
});

describe("listingText", () => {
  it("gives the words of a known status", () => {
    expect(listingText("timeout")).toBe(LISTING_REASONS.timeout);
  });

  it("says the platform's SSH key waits for the vault", () => {
    expect(listingText("vault_unavailable")).toBe(
      "The platform's SSH key cannot be read right now: the vault is not answering. Try again in a moment.",
    );
  });

  it("reads an unknown status as failed", () => {
    expect(listingText("bogus")).toBe(LISTING_REASONS.failed);
    expect(listingText("ok")).toBe(LISTING_REASONS.failed);
  });
});
