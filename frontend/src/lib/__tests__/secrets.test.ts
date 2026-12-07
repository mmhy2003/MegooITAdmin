import { beforeEach, describe, expect, it, vi } from "vitest";
import { type GrantOut, type ServerGroup, switchesFor } from "@/lib/access";
import { ApiError, apiFetch } from "@/lib/api";
import {
  createSecret,
  deleteSecret,
  formatDay,
  listSecrets,
  rotateSecret,
  rotationState,
  SECRET_TYPES,
  secretScopes,
  secretUsage,
  setSecretServers,
  todayOf,
  TYPE_LABELS,
  updateSecret,
  VALUE_RULE,
  valueProblem,
  valueRefused,
} from "@/lib/secrets";

vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }));
vi.mock("@/lib/auth/navigate");

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValue(undefined);
});

describe("SECRET_TYPES and TYPE_LABELS", () => {
  it("name the four types", () => {
    expect(SECRET_TYPES).toEqual(["ssh_key", "password", "api_token", "database_credential"]);
    expect(SECRET_TYPES.map((t) => TYPE_LABELS[t])).toEqual([
      "SSH key",
      "Password",
      "API token",
      "Database credential",
    ]);
  });
});

describe("rotationState", () => {
  it("is none without a rotation date", () => {
    expect(rotationState(null, "2026-12-07")).toEqual({ kind: "none" });
  });

  it("is due on the rotation date and after it", () => {
    expect(rotationState("2026-12-07", "2026-12-07")).toEqual({ kind: "due" });
    expect(rotationState("2026-12-06", "2026-12-07")).toEqual({ kind: "due" });
  });

  it("is soon in the 14 days before it", () => {
    expect(rotationState("2026-12-08", "2026-12-07")).toEqual({ kind: "soon", days: 1 });
    expect(rotationState("2026-12-21", "2026-12-07")).toEqual({ kind: "soon", days: 14 });
  });

  it("is none 15 days before it", () => {
    expect(rotationState("2026-12-22", "2026-12-07")).toEqual({ kind: "none" });
  });

  it("counts across a month end", () => {
    expect(rotationState("2026-03-02", "2026-02-27")).toEqual({ kind: "soon", days: 3 });
  });
});

describe("todayOf", () => {
  it("gives the local day", () => {
    expect(todayOf(new Date(2026, 0, 5, 23, 30))).toBe("2026-01-05");
  });
});

describe("formatDay", () => {
  it("formats an ISO day without moving it", () => {
    expect(formatDay("2026-01-05")).toBe("5 Jan 2026");
  });
});

describe("valueProblem", () => {
  it("asks for a value when it is empty", () => {
    expect(valueProblem("")).toBe("Enter the value.");
  });

  it("refuses fewer than 8 bytes, not counting surrounding whitespace", () => {
    expect(valueProblem("1234567")).toBe("A value needs at least 8 characters.");
    expect(valueProblem("  1234567  ")).toBe("A value needs at least 8 characters.");
  });

  it("counts bytes, not characters", () => {
    expect(valueProblem("12345678")).toBeNull();
    expect(valueProblem("é".repeat(4))).toBeNull();
  });

  it("refuses a NUL", () => {
    expect(valueProblem("1234\u00005678")).toBe("A value cannot hold a NUL character.");
  });

  it("refuses more than 64 KiB", () => {
    expect(valueProblem("a".repeat(65_536))).toBeNull();
    expect(valueProblem("a".repeat(65_537))).toBe("A value is at most 64 KiB.");
  });
});

describe("VALUE_RULE", () => {
  it("states the rule", () => {
    expect(VALUE_RULE).toBe("The value must be 8 bytes to 64 KiB, without a NUL character.");
  });
});

describe("valueRefused", () => {
  it("is true for a 422 that names the value", () => {
    const body = { detail: [{ loc: ["body", "value"], msg: "Value error" }] };
    expect(valueRefused(new ApiError(422, "invalid", body))).toBe(true);
  });

  it("is false for another field, another status or another error", () => {
    const other = { detail: [{ loc: ["body", "env_var"], msg: "bad" }] };
    expect(valueRefused(new ApiError(422, "invalid", other))).toBe(false);
    expect(valueRefused(new ApiError(400, "invalid", { detail: [{ loc: ["body", "value"] }] }))).toBe(false);
    expect(valueRefused(new ApiError(422, "invalid", { detail: "invalid" }))).toBe(false);
    expect(valueRefused(new Error("value"))).toBe(false);
  });
});

describe("secretScopes", () => {
  const groups = [{ id: "g-1" }, { id: "g-2" }] as ServerGroup[];
  const grants: GrantOut[] = [
    { group_id: "g-1", group_name: "one", role: "admin", ...switchesFor("admin") },
    { group_id: "g-2", group_name: "two", role: "admin", ...switchesFor("admin"), manage_secrets: false },
  ];

  it("gives an Owner the platform and every group", () => {
    expect(secretScopes("owner", [], groups)).toEqual({ platform: true, groupIds: ["g-1", "g-2"] });
  });

  it("gives an Admin the groups where they hold Manage secrets", () => {
    expect(secretScopes(null, grants, groups)).toEqual({ platform: false, groupIds: ["g-1"] });
  });

  it("gives an Auditor nothing", () => {
    expect(secretScopes("auditor", grants, groups)).toEqual({ platform: false, groupIds: [] });
  });
});

describe("the calls", () => {
  it("lists the secrets, in the background when asked", async () => {
    await listSecrets();
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets", { background: false });
    await listSecrets(true);
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets", { background: true });
  });

  it("creates a secret", async () => {
    const body = {
      name: "db",
      group_id: "g-1",
      type: "password" as const,
      description: null,
      env_var: "DB_PASSWORD",
      rotate_by: null,
      value: "12345678",
      server_ids: ["s-1"],
    };
    await createSecret(body);
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets", { method: "POST", body });
  });

  it("changes a secret's details", async () => {
    await updateSecret("x-1", { rotate_by: "2027-01-01" });
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets/x-1", { method: "PATCH", body: { rotate_by: "2027-01-01" } });
  });

  it("rotates a value", async () => {
    await rotateSecret("x-1", { value: "12345678", rotate_by: null });
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets/x-1/value", {
      method: "PUT",
      body: { value: "12345678", rotate_by: null },
    });
  });

  it("sets the allowed servers", async () => {
    await setSecretServers("x-1", ["s-1", "s-2"]);
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets/x-1/servers", {
      method: "PUT",
      body: { server_ids: ["s-1", "s-2"] },
    });
  });

  it("reads the usage log, with the page only after the first", async () => {
    await secretUsage("x-1");
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets/x-1/usage");
    await secretUsage("x-1", 2);
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets/x-1/usage?page=2");
  });

  it("deletes a secret", async () => {
    await deleteSecret("x-1");
    expect(apiFetch).toHaveBeenLastCalledWith("/secrets/x-1", { method: "DELETE" });
  });
});
