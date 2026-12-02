import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  accountErrorText,
  addDesktopAccount,
  changeDesktopAccount,
  getDesktopAccess,
  listDesktopAccounts,
  MAX_DESKTOP_ACCOUNTS,
  removeDesktopAccount,
} from "@/lib/desktop/accounts";

vi.mock("@/lib/auth/navigate", () => ({ goTo: vi.fn() }));

const fetchMock = vi.fn();

function answer(body: unknown, status = 200) {
  fetchMock.mockResolvedValue(
    status === 204
      ? new Response(null, { status })
      : new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }),
  );
}

function call(index = 0): [string, RequestInit] {
  return fetchMock.mock.calls[index] as [string, RequestInit];
}

const ACCOUNT = {
  id: "a-1",
  username: "Administrator",
  domain: "CORP",
  label: "CORP\\Administrator",
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
};

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("listDesktopAccounts", () => {
  it("reads the server's accounts", async () => {
    answer([ACCOUNT]);
    await expect(listDesktopAccounts("s-1")).resolves.toEqual([ACCOUNT]);
    const [url, init] = call();
    expect(url).toBe("/api/servers/s-1/desktop-accounts");
    expect(init.method).toBe("GET");
  });
});

describe("addDesktopAccount", () => {
  it("posts the user name, the domain and the password", async () => {
    answer(ACCOUNT, 201);
    const body = { username: "Administrator", domain: "CORP", password: "s3cret" };

    await expect(addDesktopAccount("s-1", body)).resolves.toEqual(ACCOUNT);

    const [url, init] = call();
    expect(url).toBe("/api/servers/s-1/desktop-accounts");
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify(body));
  });

  it("posts a VNC password without a user name", async () => {
    answer({ ...ACCOUNT, username: null, domain: null, label: "VNC password" }, 201);
    await addDesktopAccount("s-1", { username: null, domain: null, password: "vnc" });
    expect(call()[1].body).toBe(JSON.stringify({ username: null, domain: null, password: "vnc" }));
  });
});

describe("changeDesktopAccount", () => {
  it("patches only the fields given", async () => {
    answer({ ...ACCOUNT, domain: null, label: "Administrator" });

    await changeDesktopAccount("s-1", "a-1", { domain: null });

    const [url, init] = call();
    expect(url).toBe("/api/servers/s-1/desktop-accounts/a-1");
    expect(init.method).toBe("PATCH");
    expect(init.body).toBe(JSON.stringify({ domain: null }));
  });
});

describe("removeDesktopAccount", () => {
  it("deletes the account", async () => {
    answer(null, 204);
    await removeDesktopAccount("s-1", "a-1");
    const [url, init] = call();
    expect(url).toBe("/api/servers/s-1/desktop-accounts/a-1");
    expect(init.method).toBe("DELETE");
  });
});

describe("getDesktopAccess", () => {
  it("reads what the connect dialog needs", async () => {
    const access = {
      protocol: "rdp",
      accounts: [{ id: "a-1", label: "CORP\\Administrator" }],
      require_reason: true,
      require_second_factor: false,
      second_factor_fresh_until: null,
      hours: null,
      hours_allow_now: true,
      local_time: null,
      idle_minutes: 15,
      clipboard: false,
      drive: true,
    };
    answer(access);

    await expect(getDesktopAccess("s-1")).resolves.toEqual(access);

    const [url, init] = call();
    expect(url).toBe("/api/servers/s-1/desktop-access");
    expect(init.method).toBe("GET");
  });
});

describe("accountErrorText", () => {
  it.each([
    ["account_exists", "This server has that account already."],
    ["too_many_accounts", `A server allows up to ${MAX_DESKTOP_ACCOUNTS} desktop accounts.`],
    ["username_required", "A Windows desktop needs a user name."],
    ["desktop_off", "This server offers no desktop."],
  ])("%s → %s", (detail, text) => {
    expect(accountErrorText(detail)).toBe(text);
  });

  it("falls back for a detail it does not know", () => {
    expect(accountErrorText("something_new")).toBe("The account could not be saved. Try again.");
  });

  it("keeps up to eight accounts, as the backend", () => {
    expect(MAX_DESKTOP_ACCOUNTS).toBe(8);
  });
});
