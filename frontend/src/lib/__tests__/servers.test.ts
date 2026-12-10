import { describe, expect, it } from "vitest";
import {
  addressOf,
  addTag,
  addTerminalAccount,
  bodyOf,
  CHECK_LABELS,
  changesOf,
  checkCommandAccount,
  cleanTag,
  connectOptions,
  DEFAULT_INTERVAL,
  DEFAULT_PORT,
  draftOf,
  filtersFrom,
  fingerprintCommand,
  isCertificate,
  listPath,
  MAX_TAGS,
  MAX_TERMINAL_ACCOUNTS,
  type Server,
  TERMINAL_ACCOUNT_PATTERN,
} from "@/lib/servers";

const SERVER: Server = {
  id: "s-1",
  name: "web-01",
  address: "web-01.example.com",
  port: 22,
  os: "linux",
  role: "web",
  tags: ["eu-west", "nginx"],
  group_id: "g-staging",
  group_name: "staging",
  connection_settings: { username: "megoo", terminal_accounts: [] },
  host_key: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  can_manage: true,
  host_key_state: "not_pinned",
  host_key_fingerprint: null,
  host_key_type: null,
  host_key_pinned_at: null,
  host_key_changed_at: null,
  host_key_offered: null,
  can_connect: true,
  can_view_logs: false,
  can_view_processes: false,
  can_manage_processes: false,
  can_manage_services: false,
  metrics_interval_seconds: 5,
  monitoring: null,
  desktop_protocol: null,
  desktop_account_count: 0,
  can_connect_desktop: false,
  certificate: null,
};

describe("DEFAULT_PORT", () => {
  it("is SSH for Linux and RDP for Windows", () => {
    expect(DEFAULT_PORT).toEqual({ linux: 22, windows: 3389 });
  });
});

describe("DEFAULT_INTERVAL", () => {
  it("starts the interval at DEFAULT_INTERVAL", () => {
    expect(DEFAULT_INTERVAL).toBe(5);
  });
});

describe("cleanTag", () => {
  it("trims and lowercases", () => {
    expect(cleanTag(" Web ")).toBe("web");
  });

  it.each(["", "-web", "a b", "web!", "x".repeat(33)])("refuses %j", (raw) => {
    expect(cleanTag(raw)).toBeNull();
  });
});

describe("addTag", () => {
  it("adds a cleaned tag", () => {
    expect(addTag(["db"], " Web")).toEqual(["db", "web"]);
  });

  it("ignores a duplicate and an invalid tag", () => {
    const tags = ["web"];
    expect(addTag(tags, "WEB")).toBe(tags);
    expect(addTag(tags, "a b")).toBe(tags);
  });

  it("ignores a tag past the limit", () => {
    const tags = Array.from({ length: MAX_TAGS }, (_, i) => `t${i}`);
    expect(addTag(tags, "one-more")).toBe(tags);
  });
});

describe("draftOf", () => {
  it("starts a new server as Linux on port 22 with the megoo account", () => {
    expect(draftOf(null, "g")).toEqual({
      name: "",
      address: "",
      group_id: "g",
      os: "linux",
      port: 22,
      interval: 5,
      role: "",
      tags: [],
      username: "megoo",
      terminalAccounts: [],
      vncPort: "",
      commandAccount: "",
    });
  });

  it("copies a server, its missing role as empty", () => {
    expect(draftOf({ ...SERVER, role: null, metrics_interval_seconds: 3 }, "g")).toEqual({
      name: "web-01",
      address: "web-01.example.com",
      group_id: "g-staging",
      os: "linux",
      port: 22,
      interval: 3,
      role: "",
      tags: ["eu-west", "nginx"],
      username: "megoo",
      terminalAccounts: [],
      vncPort: "",
      commandAccount: "",
    });
  });

  it("copies the terminal accounts in their order", () => {
    const server = { ...SERVER, connection_settings: { username: "megoo", terminal_accounts: ["ops", "deploy"] } };
    expect(draftOf(server, "g").terminalAccounts).toEqual(["ops", "deploy"]);
  });

  it("copies the VNC port as text", () => {
    const server = { ...SERVER, connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: 5901 } };
    expect(draftOf(server, "g").vncPort).toBe("5901");
  });

  it("copies the command account, none as empty", () => {
    const server = {
      ...SERVER,
      connection_settings: { username: "megoo", terminal_accounts: [], command_account: "megoo-run" },
    };
    expect(draftOf(server, "g").commandAccount).toBe("megoo-run");
    const none = { ...SERVER, connection_settings: { ...server.connection_settings, command_account: null } };
    expect(draftOf(none, "g").commandAccount).toBe("");
  });
});

describe("bodyOf", () => {
  it("trims, drops an empty role and sorts the tags", () => {
    expect(
      bodyOf({
        name: " web-01 ",
        address: " 10.0.0.1 ",
        group_id: "g",
        os: "windows",
        port: 3389,
        interval: 7,
        role: "  ",
        tags: ["web", "db"],
        username: " admin ",
        terminalAccounts: ["ops", "deploy"],
        vncPort: "",
        commandAccount: "",
      }),
    ).toEqual({
      name: "web-01",
      address: "10.0.0.1",
      group_id: "g",
      os: "windows",
      port: 3389,
      metrics_interval_seconds: 7,
      role: null,
      tags: ["db", "web"],
      connection_settings: {
        username: "admin",
        terminal_accounts: ["ops", "deploy"],
        vnc_port: null,
        command_account: null,
      },
    });
  });

  it("round-trips a server's connection settings", () => {
    const server = {
      ...SERVER,
      connection_settings: {
        username: "megoo",
        terminal_accounts: ["ops", "deploy"],
        vnc_port: 5900,
        command_account: null,
      },
    };
    expect(bodyOf(draftOf(server, "g")).connection_settings).toEqual(server.connection_settings);
  });

  it("sends the VNC port as a number, an empty one as null", () => {
    expect(bodyOf({ ...draftOf(null, "g"), vncPort: " 5901 " }).connection_settings.vnc_port).toBe(5901);
    expect(bodyOf({ ...draftOf(null, "g"), vncPort: " " }).connection_settings.vnc_port).toBeNull();
  });

  it("sends no VNC port for a Windows server", () => {
    expect(bodyOf({ ...draftOf(null, "g"), os: "windows", vncPort: "5901" }).connection_settings.vnc_port).toBeNull();
  });

  it("round-trips a server with a command account", () => {
    const server = {
      ...SERVER,
      connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: null, command_account: "megoo-run" },
    };
    expect(bodyOf(draftOf(server, "g")).connection_settings).toEqual(server.connection_settings);
  });

  it("sends a trimmed command account, an empty one as null", () => {
    expect(bodyOf({ ...draftOf(null, "g"), commandAccount: " megoo-run " }).connection_settings.command_account).toBe(
      "megoo-run",
    );
    expect(bodyOf({ ...draftOf(null, "g"), commandAccount: " " }).connection_settings.command_account).toBeNull();
  });

  it("sends no command account for a Windows server", () => {
    const draft = { ...draftOf(null, "g"), os: "windows" as const, commandAccount: "megoo-run" };
    expect(bodyOf(draft).connection_settings.command_account).toBeNull();
  });

  it("keeps a role", () => {
    expect(bodyOf({ ...draftOf(null, "g"), role: " web " }).role).toBe("web");
  });
});

describe("changesOf", () => {
  it("is empty for an unchanged draft", () => {
    const draft = { ...draftOf(SERVER, "g"), tags: ["nginx", "eu-west"], address: "WEB-01.Example.com" };
    expect(changesOf(SERVER, draft)).toEqual({});
  });

  it("holds only the port after a port change", () => {
    expect(changesOf(SERVER, { ...draftOf(SERVER, "g"), port: 2222 })).toEqual({ port: 2222 });
  });

  it("holds only the interval after it changed", () => {
    expect(changesOf(SERVER, { ...draftOf(SERVER, "g"), interval: 10 })).toEqual({ metrics_interval_seconds: 10 });
  });

  it("holds the group after a move", () => {
    expect(changesOf(SERVER, { ...draftOf(SERVER, "g"), group_id: "g-production" })).toEqual({
      group_id: "g-production",
    });
  });

  it("holds a removed role, the tags and the account", () => {
    expect(changesOf(SERVER, { ...draftOf(SERVER, "g"), role: "", tags: ["db"], username: "root" })).toEqual({
      role: null,
      tags: ["db"],
      connection_settings: { username: "root", terminal_accounts: [], vnc_port: null, command_account: null },
    });
  });

  it("holds both connection settings after the accounts changed", () => {
    expect(changesOf(SERVER, { ...draftOf(SERVER, "g"), terminalAccounts: ["ops"] })).toEqual({
      connection_settings: { username: "megoo", terminal_accounts: ["ops"], vnc_port: null, command_account: null },
    });
  });

  it("compares the accounts in order", () => {
    const server = { ...SERVER, connection_settings: { username: "megoo", terminal_accounts: ["ops", "deploy"] } };
    expect(changesOf(server, draftOf(server, "g"))).toEqual({});
    expect(changesOf(server, { ...draftOf(server, "g"), terminalAccounts: ["deploy", "ops"] })).toEqual({
      connection_settings: {
        username: "megoo",
        terminal_accounts: ["deploy", "ops"],
        vnc_port: null,
        command_account: null,
      },
    });
  });

  it("holds the connection settings only after the VNC port changed", () => {
    const server = { ...SERVER, connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: 5900 } };
    expect(changesOf(server, draftOf(server, "g"))).toEqual({});
    expect(changesOf(server, { ...draftOf(server, "g"), vncPort: "5901" })).toEqual({
      connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: 5901, command_account: null },
    });
    expect(changesOf(server, { ...draftOf(server, "g"), vncPort: "" })).toEqual({
      connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: null, command_account: null },
    });
  });

  it("treats a server stored without a VNC port as having none", () => {
    expect(changesOf(SERVER, { ...draftOf(SERVER, "g"), vncPort: "" })).toEqual({});
  });

  it("holds the connection settings only after the command account changed", () => {
    expect(changesOf(SERVER, { ...draftOf(SERVER, "g"), commandAccount: "megoo-run" })).toEqual({
      connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: null, command_account: "megoo-run" },
    });
    const server = {
      ...SERVER,
      connection_settings: { username: "megoo", terminal_accounts: [], command_account: "megoo-run" },
    };
    expect(changesOf(server, draftOf(server, "g"))).toEqual({});
    expect(changesOf(server, { ...draftOf(server, "g"), commandAccount: "" })).toEqual({
      connection_settings: { username: "megoo", terminal_accounts: [], vnc_port: null, command_account: null },
    });
  });
});

describe("addTerminalAccount", () => {
  it("adds a trimmed account at the end", () => {
    expect(addTerminalAccount(["ops"], " deploy ")).toEqual(["ops", "deploy"]);
  });

  it("refuses an invalid name, root, a duplicate and one too many", () => {
    expect(addTerminalAccount([], "Ops")).toBe(
      "Use a Linux user name: lowercase letters, digits, dots, dashes and underscores, up to 32.",
    );
    expect(addTerminalAccount([], "root")).toBe("A terminal may not sign in as root.");
    expect(addTerminalAccount(["ops"], "ops")).toBe("ops is listed already.");
    const full = Array.from({ length: MAX_TERMINAL_ACCOUNTS }, (_, i) => `u${i}`);
    expect(addTerminalAccount(full, "ops")).toBe("A server allows up to 8 terminal accounts.");
  });
});

describe("checkCommandAccount", () => {
  it("accepts another account, and none", () => {
    expect(checkCommandAccount("megoo-run", "megoo")).toBeNull();
    expect(checkCommandAccount(" ", "megoo")).toBeNull();
  });

  it("refuses an invalid name, root and the login account", () => {
    expect(checkCommandAccount("Run", "megoo")).toBe(
      "Use a Linux user name: lowercase letters, digits, dots, dashes and underscores, up to 32.",
    );
    expect(checkCommandAccount("root", "megoo")).toBe("Commands may not run as root.");
    expect(checkCommandAccount("megoo", " megoo ")).toBe(
      "The command account must not be the login account: choose megoo (the login account) instead.",
    );
  });
});

describe("terminal account limits", () => {
  it("mirror the backend", () => {
    expect(MAX_TERMINAL_ACCOUNTS).toBe(8);
    expect(TERMINAL_ACCOUNT_PATTERN.test("ops")).toBe(true);
    expect(TERMINAL_ACCOUNT_PATTERN.test("_svc.1-a")).toBe(true);
    expect(TERMINAL_ACCOUNT_PATTERN.test("Ops")).toBe(false);
    expect(TERMINAL_ACCOUNT_PATTERN.test("1ops")).toBe(false);
    expect(TERMINAL_ACCOUNT_PATTERN.test("a".repeat(33))).toBe(false);
  });
});

describe("filtersFrom", () => {
  it("reads the group and every tag, cleaned and once", () => {
    expect(filtersFrom(new URLSearchParams("group=g1&tag=Web&tag=web&tag=db"))).toEqual({
      group: "g1",
      tags: ["web", "db"],
    });
  });

  it("is empty without parameters, and drops an invalid tag", () => {
    expect(filtersFrom(new URLSearchParams("tag=a%20b"))).toEqual({ group: null, tags: [] });
  });
});

describe("addressOf", () => {
  it("is the bare page without filters", () => {
    expect(addressOf("/servers", { group: null, tags: [] })).toBe("/servers");
    expect(addressOf("/", { group: null, tags: [] })).toBe("/");
  });

  it("holds the group", () => {
    expect(addressOf("/servers", { group: "g1", tags: [] })).toBe("/servers?group=g1");
  });

  it("holds the group and every tag", () => {
    expect(addressOf("/servers", { group: "g1", tags: ["web", "db"] })).toBe("/servers?group=g1&tag=web&tag=db");
    expect(addressOf("/servers", { group: null, tags: ["web"] })).toBe("/servers?tag=web");
  });

  it("appends the other parameters after the group and the tags", () => {
    expect(addressOf("/", { group: "g", tags: ["web"] }, { view: "table" })).toBe("/?group=g&tag=web&view=table");
    expect(addressOf("/", { group: null, tags: [] }, { view: "table" })).toBe("/?view=table");
  });
});

describe("listPath", () => {
  it("is the bare list without filters", () => {
    expect(listPath({ group: null, tags: [] })).toBe("/servers");
  });

  it("asks for the group", () => {
    expect(listPath({ group: "g1", tags: [] })).toBe("/servers?group_id=g1");
  });

  it("asks for the group and every tag", () => {
    expect(listPath({ group: "g1", tags: ["web", "db"] })).toBe("/servers?group_id=g1&tag=web&tag=db");
    expect(listPath({ group: null, tags: ["web"] })).toBe("/servers?tag=web");
  });
});

describe("fingerprintCommand", () => {
  it.each([
    ["ssh-ed25519", "ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub"],
    [null, "ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub"],
    ["ecdsa-sha2-nistp256", "ssh-keygen -lf /etc/ssh/ssh_host_ecdsa_key.pub"],
    ["ssh-rsa", "ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub"],
    ["rsa-sha2-512", "ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub"],
  ])("%s → %s", (type, command) => {
    expect(fingerprintCommand(type)).toBe(command);
  });

  it("prints the RDP certificate's SHA-256 with PowerShell for x509", () => {
    const command = fingerprintCommand("x509");
    expect(command).toContain("Win32_TSGeneralSetting");
    expect(command).toContain("SSLCertificateSHA1Hash");
    expect(command).toContain("Cert:\\LocalMachine\\Remote Desktop\\");
    expect(command).toContain("GetCertHash('SHA256')");
    expect(command).toContain("-join ':'");
  });
});

describe("isCertificate", () => {
  it("is true only for an RDP certificate", () => {
    expect(isCertificate("x509")).toBe(true);
    expect(isCertificate("ssh-ed25519")).toBe(false);
    expect(isCertificate(null)).toBe(false);
  });
});

describe("CHECK_LABELS", () => {
  it("names the eight checks", () => {
    expect(Object.keys(CHECK_LABELS).sort()).toEqual([
      "command_account",
      "host_key",
      "in_log_groups",
      "not_in_docker_group",
      "not_root",
      "platform_key",
      "sudo_checker",
      "sudo_limited",
    ]);
  });
});

describe("connectOptions", () => {
  const PINNED: Server = {
    ...SERVER,
    host_key_state: "pinned",
    connection_settings: { username: "megoo", terminal_accounts: ["ops"] },
  };
  const WINDOWS: Server = {
    ...SERVER,
    os: "windows",
    host_key_state: "pinned",
    can_connect: false,
    desktop_protocol: "rdp",
    desktop_account_count: 1,
    can_connect_desktop: true,
  };

  it.each<[string, Server, ReturnType<typeof connectOptions>]>([
    ["a terminal with Connect SSH, a pinned key and an account", PINNED,
      { terminal: true, desktop: null, logs: false }],
    ["no terminal without Connect SSH", { ...PINNED, can_connect: false },
      { terminal: false, desktop: null, logs: false }],
    ["no terminal while the key is not pinned", { ...PINNED, host_key_state: "not_pinned" },
      { terminal: false, desktop: null, logs: false }],
    ["no terminal while the key changed", { ...PINNED, host_key_state: "changed" },
      { terminal: false, desktop: null, logs: false }],
    ["no terminal without a terminal account", { ...PINNED, connection_settings: SERVER.connection_settings },
      { terminal: false, desktop: null, logs: false }],
    ["logs on Linux with View logs", { ...SERVER, can_view_logs: true },
      { terminal: false, desktop: null, logs: true }],
    ["no logs on Windows, even with View logs", { ...WINDOWS, can_view_logs: true },
      { terminal: false, desktop: "ready", logs: false }],
    ["a ready RDP desktop with an account and a pinned certificate", WINDOWS,
      { terminal: false, desktop: "ready", logs: false }],
    ["no desktop without Connect desktop", { ...WINDOWS, can_connect_desktop: false },
      { terminal: false, desktop: null, logs: false }],
    ["a desktop that needs an account", { ...WINDOWS, desktop_account_count: 0 },
      { terminal: false, desktop: "no_account", logs: false }],
    ["an RDP desktop that needs a pinned certificate", { ...WINDOWS, host_key_state: "not_pinned" },
      { terminal: false, desktop: "not_pinned", logs: false }],
    ["an account is asked for before the certificate", { ...WINDOWS, desktop_account_count: 0, host_key_state: "none" },
      { terminal: false, desktop: "no_account", logs: false }],
    ["a VNC desktop ready without a pinned key",
      { ...SERVER, desktop_protocol: "vnc", desktop_account_count: 1, can_connect_desktop: true },
      { terminal: false, desktop: "ready", logs: false }],
    ["all three on a Linux server",
      { ...PINNED, can_view_logs: true, desktop_protocol: "vnc", desktop_account_count: 2, can_connect_desktop: true },
      { terminal: true, desktop: "ready", logs: true }],
  ])("%s", (_name, server, expected) => {
    expect(connectOptions(server)).toEqual(expected);
  });
});
