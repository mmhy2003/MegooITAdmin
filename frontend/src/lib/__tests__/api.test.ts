import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiDownload, apiFetch } from "@/lib/api";
import { goTo } from "@/lib/auth/navigate";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

function answer(body: unknown, status = 200) {
  fetchMock.mockResolvedValue(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
}

async function failure(promise: Promise<unknown>): Promise<ApiError> {
  const error = await promise.then(() => null, (e: unknown) => e);
  expect(error).toBeInstanceOf(ApiError);
  return error as ApiError;
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  window.history.pushState({}, "", "/");
});

afterEach(() => {
  fetchMock.mockReset();
  vi.mocked(goTo).mockReset();
  vi.unstubAllGlobals();
});

describe("apiFetch", () => {
  it("sends JSON with its content type and returns JSON", async () => {
    answer({ status: "mfa_required" });

    await expect(apiFetch("/auth/login", { body: { email: "a@b.c", password: "pw" } })).resolves.toEqual({ status: "mfa_required" });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/auth/login");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("same-origin");
    expect(init.headers).toEqual({ "content-type": "application/json" });
    expect(init.body).toBe(JSON.stringify({ email: "a@b.c", password: "pw" }));
  });

  it("uses GET without a body, and the given method otherwise", async () => {
    answer({ sessions: [] });
    await apiFetch("/auth/sessions");
    expect((fetchMock.mock.calls[0] as [string, RequestInit])[1].method).toBe("GET");

    answer({});
    await apiFetch("/auth/sessions/s1", { method: "DELETE" });
    expect((fetchMock.mock.calls[1] as [string, RequestInit])[1].method).toBe("DELETE");
  });

  it("marks a background request with X-Megoo-Background", async () => {
    answer([]);
    await apiFetch("/servers", { background: true });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.headers).toEqual({ "x-megoo-background": "1" });
    expect(init.method).toBe("GET");
  });

  it("sends no background header otherwise", async () => {
    answer([]);
    await apiFetch("/servers");

    expect((fetchMock.mock.calls[0] as [string, RequestInit])[1].headers).toBeUndefined();
  });

  it("keeps the content type beside the background header", async () => {
    answer({});
    await apiFetch("/x", { body: {}, background: true });

    expect((fetchMock.mock.calls[0] as [string, RequestInit])[1].headers).toEqual({
      "content-type": "application/json",
      "x-megoo-background": "1",
    });
  });

  it("returns undefined on a 204", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    await expect(apiFetch("/auth/logout", { method: "POST" })).resolves.toBeUndefined();
  });

  it("throws an ApiError with the detail", async () => {
    answer({ detail: "invalid_credentials" }, 401);
    const error = await failure(apiFetch("/auth/login", { body: {} }));
    expect(error.status).toBe(401);
    expect(error.detail).toBe("invalid_credentials");
  });

  it("keeps the other fields of a refusal in body", async () => {
    const member = { name: "sshd", pid: 812, protection: "sshd" };
    answer({ detail: "protected", member }, 409);
    const error = await failure(apiFetch("/servers/s1/units/sshd.service/stop", { body: {} }));
    expect(error.detail).toBe("protected");
    expect(error.body.member).toEqual(member);
  });

  it("gives a refusal with only a detail that detail as its body", async () => {
    answer({ detail: "not_found" }, 409);
    const error = await failure(apiFetch("/servers/s1/containers/c1/stop", { body: {} }));
    expect(error.body).toEqual({ detail: "not_found" });
  });

  it("gives a refusal that is not JSON an empty body", async () => {
    fetchMock.mockResolvedValue(new Response("Bad Gateway", { status: 502 }));
    const error = await failure(apiFetch("/servers"));
    expect(error.detail).toBe("invalid");
    expect(error.body).toEqual({});
  });

  it("turns a list detail into invalid", async () => {
    answer({ detail: [{ loc: ["body", "email"], msg: "field required" }] }, 422);
    const error = await failure(apiFetch("/auth/login", { body: {} }));
    expect(error.status).toBe(422);
    expect(error.detail).toBe("invalid");
  });

  it("turns a failed fetch into ApiError(0, unreachable)", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const error = await failure(apiFetch("/auth/session"));
    expect(error.status).toBe(0);
    expect(error.detail).toBe("unreachable");
  });

  it("sends a signed-out person to sign-in, keeping the page in next", async () => {
    window.history.pushState({}, "", "/servers");
    answer({ detail: "not_signed_in" }, 401);

    const error = await failure(apiFetch("/servers"));

    expect(error.detail).toBe("not_signed_in");
    expect(goTo).toHaveBeenCalledWith("/login?next=%2Fservers");
  });

  it.each(["/login", "/setup", "/invite"])("does not redirect on %s", async (path) => {
    window.history.pushState({}, "", path);
    answer({ detail: "not_signed_in" }, 401);

    await failure(apiFetch("/auth/login/mfa", { body: { code: "123456" } }));

    expect(goTo).not.toHaveBeenCalled();
  });
});

describe("apiFetch with raw", () => {
  it("sends the Blob as the body with the octet-stream header, with POST", async () => {
    answer({ ok: true });
    const file = new Blob(["PK"], { type: "application/zip" });

    await expect(apiFetch("/audit/exports/verify", { raw: file })).resolves.toEqual({ ok: true });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/audit/exports/verify");
    expect(init.method).toBe("POST");
    expect(init.headers).toEqual({ "content-type": "application/octet-stream" });
    expect(init.body).toBe(file);
  });
});

describe("apiDownload", () => {
  function file(disposition: string | null) {
    const headers: Record<string, string> = { "content-type": "application/zip" };
    if (disposition !== null) headers["content-disposition"] = disposition;
    fetchMock.mockResolvedValue(new Response("PK zip bytes", { status: 200, headers }));
  }

  it("returns the body as a Blob, and sends the body as JSON with POST", async () => {
    file('attachment; filename="audit-export.zip"');

    const { blob } = await apiDownload("/audit/exports?q=x", { body: { format: "csv", reason: null } });

    expect(await blob.text()).toBe("PK zip bytes");
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/audit/exports?q=x");
    expect(init.method).toBe("POST");
    expect(init.headers).toEqual({ "content-type": "application/json" });
    expect(init.body).toBe(JSON.stringify({ format: "csv", reason: null }));
  });

  it("reads the quoted filename", async () => {
    file('attachment; filename="audit-export-20261215T101500Z-1a2b3c4d.zip"');
    const { name } = await apiDownload("/audit/exports", { body: {} });
    expect(name).toBe("audit-export-20261215T101500Z-1a2b3c4d.zip");
  });

  it("prefers the decoded UTF-8 filename", async () => {
    file("attachment; filename=\"fallback.zip\"; filename*=UTF-8''r%C3%A9sum%C3%A9%20export.zip");
    const { name } = await apiDownload("/audit/exports", { body: {} });
    expect(name).toBe("résumé export.zip");
  });

  it("gives no name without a Content-Disposition", async () => {
    file(null);
    const { name } = await apiDownload("/audit/exports", { body: {} });
    expect(name).toBeNull();
  });

  it("throws an ApiError on a refusal with a JSON body", async () => {
    answer({ detail: "export_too_large" }, 422);
    const error = await failure(apiDownload("/audit/exports", { body: {} }));
    expect(error.status).toBe(422);
    expect(error.detail).toBe("export_too_large");
  });

  it("sends a signed-out person to sign-in", async () => {
    window.history.pushState({}, "", "/audit");
    answer({ detail: "not_signed_in" }, 401);

    await failure(apiDownload("/audit/exports", { body: {} }));

    expect(goTo).toHaveBeenCalledWith("/login?next=%2Faudit");
  });

  it("turns a failed fetch into ApiError(0, unreachable)", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const error = await failure(apiDownload("/audit/exports", { body: {} }));
    expect(error.status).toBe(0);
  });
});
