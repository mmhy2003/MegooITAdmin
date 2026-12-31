import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import {
  changeEntry,
  createEntry,
  deleteEntry,
  getEntry,
  getReview,
  getVersion,
  isSecretLike,
  listEntries,
  listVersions,
  type NewEntry,
  restoreEntry,
  verifyEntry,
} from "@/lib/kb/api";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

function answer(status: number, json: unknown): Promise<Response> {
  const body = status === 204 ? null : JSON.stringify(json);
  return Promise.resolve(new Response(body, { status, headers: { "content-type": "application/json" } }));
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockImplementation(() => answer(200, {}));
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

function sent(): { url: string; method: string; body: unknown } {
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
  const json = init.body === undefined ? undefined : JSON.parse(init.body as string);
  return { url, method: init.method ?? "", body: json };
}

const draft = { title: "nginx will not start", body: "Check the port.", tags: ["web"], server_ids: ["s1"] };

describe("the reads", () => {
  it("lists the first page without a query", async () => {
    await listEntries({}, 1);
    expect(sent()).toEqual({ url: "/api/kb/entries", method: "GET", body: undefined });
  });

  it("lists with the filters set and the page after the first", async () => {
    await listEntries({ q: "nginx", tag: "web" }, 2);
    expect(sent().url).toBe("/api/kb/entries?q=nginx&tag=web&page=2");
  });

  it("sends every filter, leaving blank ones out", async () => {
    await listEntries({ q: "", type: "runbook", state: "stale", group: "g1", server: "s1" }, 1);
    expect(sent().url).toBe("/api/kb/entries?type=runbook&state=stale&group=g1&server=s1");
  });

  it("reads an entry, its versions, one version and the review queue", async () => {
    await getEntry("e1");
    await listVersions("e1");
    await getVersion("e1", 3);
    await getReview();
    const urls = fetchMock.mock.calls.map(([url]) => url as string);
    expect(urls).toEqual([
      "/api/kb/entries/e1",
      "/api/kb/entries/e1/versions",
      "/api/kb/entries/e1/versions/3",
      "/api/kb/review",
    ]);
  });
});

describe("the writes", () => {
  it("creates an entry", async () => {
    const body = { group_id: "g1", type: "resolution" as const, ...draft };
    await createEntry(body);
    expect(sent()).toEqual({ url: "/api/kb/entries", method: "POST", body });
  });

  it("creates a runbook from the resolution it is promoted from", async () => {
    const body: NewEntry = { group_id: "g1", type: "runbook", ...draft, promoted_from: "e1" };
    await createEntry(body);
    expect(sent()).toEqual({ url: "/api/kb/entries", method: "POST", body });
  });

  it("changes an entry with PUT", async () => {
    const body = { ...draft, base_version: 2 };
    await changeEntry("e1", body);
    expect(sent()).toEqual({ url: "/api/kb/entries/e1", method: "PUT", body });
  });

  it("verifies a version", async () => {
    await verifyEntry("e1", 3);
    expect(sent()).toEqual({ url: "/api/kb/entries/e1/verify", method: "POST", body: { version: 3 } });
  });

  it("restores a version on top of the version the person saw", async () => {
    await restoreEntry("e1", 1, 3);
    expect(sent()).toEqual({
      url: "/api/kb/entries/e1/restore",
      method: "POST",
      body: { version: 1, base_version: 3 },
    });
  });

  it("deletes an entry", async () => {
    fetchMock.mockImplementation(() => answer(204, null));
    await expect(deleteEntry("e1")).resolves.toBeUndefined();
    expect(sent()).toEqual({ url: "/api/kb/entries/e1", method: "DELETE", body: undefined });
  });
});

describe("isSecretLike", () => {
  const refusal = {
    reason: "secret_like",
    title: "nginx will not start",
    body: "token [SECRET-LIKE]",
    findings: [{ field: "body", kind: "token", start: 6, end: 19 }],
  };

  it("reads a 422 secret-like refusal, whose detail is an object", async () => {
    fetchMock.mockImplementation(() => answer(422, { detail: refusal }));
    const error: unknown = await changeEntry("e1", { ...draft, base_version: 1 }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(isSecretLike(error)).toBe(true);
    if (isSecretLike(error)) expect(error.body.detail).toEqual(refusal);
  });

  it("is false for any other error", () => {
    expect(isSecretLike(new ApiError(422, "evidence_unclosed", { detail: "evidence_unclosed" }))).toBe(false);
    expect(isSecretLike(new ApiError(409, "invalid", { detail: refusal }))).toBe(false);
    expect(isSecretLike(new ApiError(422, "invalid", { detail: { reason: "profile_exists" } }))).toBe(false);
    expect(isSecretLike(new Error("boom"))).toBe(false);
    expect(isSecretLike(null)).toBe(false);
  });
});
