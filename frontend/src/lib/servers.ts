export type ServerOs = "linux" | "windows";
export const OS_LABELS: Record<ServerOs, string> = { linux: "Linux", windows: "Windows" };
export const DEFAULT_PORT: Record<ServerOs, number> = { linux: 22, windows: 3389 };
export const DEFAULT_USERNAME = "megoo";
export const DEFAULT_INTERVAL = 5;
export const MAX_TAGS = 20;
/** An account a terminal may sign in as: a lowercase Linux user name, as the backend checks it. */
export const TERMINAL_ACCOUNT_PATTERN = /^[a-z_][a-z0-9_.-]{0,31}$/;
export const MAX_TERMINAL_ACCOUNTS = 8;
/** The account a command account is named when the person chooses one. */
export const DEFAULT_COMMAND_ACCOUNT = "megoo-run";
/**
 * The login account the platform uses, the accounts a terminal may open as (none: terminals are off), the port of a
 * Linux server's VNC desktop (none: no desktop) and the account approved commands run as (none: the login account).
 * A row stored before VNC ports has no `vnc_port`, one stored before command accounts no `command_account`.
 */
export type ConnectionSettings = {
  username: string;
  terminal_accounts: string[];
  vnc_port?: number | null;
  command_account?: string | null;
};
export type HostKeyState = "none" | "not_pinned" | "pinned" | "changed";
/** The key a server presented when it no longer matched the pinned one. */
export type HostKeyOffer = { fingerprint: string; type: string; at: string };
export type MonitoringState = "reachable" | "unreachable" | "not_monitored";
export type MonitoringReason =
  | "unreachable"
  | "key_refused"
  | "ssh_error"
  | "no_samples"
  | "not_an_ssh_server"
  | "host_key_not_pinned"
  | "host_key_changed";
/** What the collector last wrote about a server. `reason` is a string: a newer backend may send one we do not know. */
export type Monitoring = { state: MonitoringState; reason: string | null; since: string; last_sample_at: string | null };
export type Server = {
  id: string;
  name: string;
  address: string;
  port: number;
  os: ServerOs;
  role: string | null;
  tags: string[];
  group_id: string;
  group_name: string;
  connection_settings: ConnectionSettings;
  host_key: string | null;
  created_at: string;
  updated_at: string;
  can_manage: boolean;
  host_key_state: HostKeyState;
  host_key_fingerprint: string | null;
  host_key_type: string | null;
  host_key_pinned_at: string | null;
  host_key_changed_at: string | null;
  host_key_offered: HostKeyOffer | null;
  can_connect: boolean;
  can_view_logs: boolean;
  can_view_processes: boolean;
  can_manage_processes: boolean;
  /**
   * Whether the person may act on its units and containers: a Linux server and Manage services and containers in its
   * group.
   */
  can_manage_services: boolean;
  metrics_interval_seconds: number;
  monitoring: Monitoring | null;
  /** RDP for a Windows server, VNC for a Linux one with a VNC port, otherwise none. */
  desktop_protocol: "rdp" | "vnc" | null;
  desktop_account_count: number;
  can_connect_desktop: boolean;
  /** What a pinned RDP certificate says of itself; only for a Windows server. */
  certificate: { subject: string; not_after: string } | null;
};
export type ConnectionReason =
  | "unreachable"
  | "host_key_changed"
  | "key_refused"
  | "account_is_root"
  | "account_in_docker_group"
  | "account_not_in_log_groups"
  | "sudo_checker_missing"
  | "sudo_too_wide"
  | "account_check_failed"
  | "ssh_error"
  | "rdp_error"
  | "vault_unavailable"
  | "command_account_failed";
export type CheckName =
  | "host_key"
  | "platform_key"
  | "not_root"
  | "not_in_docker_group"
  | "in_log_groups"
  | "sudo_checker"
  | "sudo_limited"
  | "command_account";
export type CheckStatus = "passed" | "failed" | "not_run";
export type ConnectionCheck = { name: CheckName; status: CheckStatus };
export type ConnectionTestResult = { ok: boolean; reason: ConnectionReason | null; checks: ConnectionCheck[] };
export type HostKeyFetchResult = {
  ok: boolean;
  reason: ConnectionReason | null;
  fingerprint: string | null;
  type: string | null;
  /** Only for a certificate: what it says of itself. */
  subject: string | null;
  not_after: string | null;
};
export const CHECK_LABELS: Record<CheckName, string> = {
  host_key: "The host key matches the pinned key",
  platform_key: "The server accepts the platform's key",
  not_root: "The account is not root",
  not_in_docker_group: "The account is not in the docker group",
  in_log_groups: "The account is in systemd-journal and adm",
  sudo_checker: "megoo-ctl answers through sudo",
  sudo_limited: "sudo allows only megoo-ctl",
  command_account: "Command account",
};
/** What a check's status means, beside its word, where the word alone says too little. */
export const CHECK_STATUS_NOTES: Partial<Record<CheckName, Record<CheckStatus, string>>> = {
  command_account: {
    passed: "signs in with the commands key and may use sudo",
    failed: "the commands key was refused, or sudo did not answer",
    not_run: "commands run as the login account",
  },
};
export const CHECK_STATUS_LABELS: Record<CheckStatus, string> = {
  passed: "Passed",
  failed: "Failed",
  not_run: "Not checked",
};
/**
 * What the dialog edits; port is a number, role "" when none, the VNC port as typed ("" when none), the command account
 * "" when commands run as the login account.
 */
export type ServerDraft = {
  name: string;
  address: string;
  group_id: string;
  os: ServerOs;
  port: number;
  interval: number;
  role: string;
  tags: string[];
  username: string;
  terminalAccounts: string[];
  vncPort: string;
  commandAccount: string;
};
/** The body of POST /api/servers. */
export type ServerBody = {
  name: string;
  address: string;
  group_id: string;
  os: ServerOs;
  port: number;
  metrics_interval_seconds: number;
  role: string | null;
  tags: string[];
  connection_settings: ConnectionSettings;
};
export type ServerFilters = { group: string | null; tags: string[] };

/** The key type of an RDP server's certificate, as the backend reports it. */
export const CERTIFICATE_TYPE = "x509";

/** Whether a desktop opens now, or what it still needs. */
export type DesktopOption = "ready" | "no_account" | "not_pinned";
/** What the person may open on a server: a terminal, its desktop (none: not offered), its logs. */
export type ConnectOptions = { terminal: boolean; desktop: DesktopOption | null; logs: boolean };

/**
 * What can be opened on `server`. A terminal needs Connect SSH, a pinned key and a terminal account; a desktop needs an
 * account and, over RDP, a pinned certificate (VNC has nothing to pin); logs need View logs on a Linux server.
 */
export function connectOptions(server: Server): ConnectOptions {
  const terminal =
    server.can_connect && server.host_key_state === "pinned" && server.connection_settings.terminal_accounts.length > 0;
  const desktop: DesktopOption | null = !server.can_connect_desktop
    ? null
    : server.desktop_account_count === 0
      ? "no_account"
      : server.desktop_protocol === "rdp" && server.host_key_state !== "pinned"
        ? "not_pinned"
        : "ready";
  return { terminal, desktop, logs: server.os === "linux" && server.can_view_logs };
}

/** Whether the key is a Windows server's RDP certificate rather than an SSH host key. */
export function isCertificate(type: string | null): boolean {
  return type === CERTIFICATE_TYPE;
}

/**
 * The PowerShell line that prints the RDP certificate's SHA-256 on a Windows server: the thumbprint Remote Desktop
 * uses, its certificate in the Remote Desktop store, and the hash as uppercase pairs joined by ":", as shown here.
 */
const CERTIFICATE_COMMAND =
  "$t = (Get-CimInstance -Namespace root\\cimv2\\TerminalServices -ClassName Win32_TSGeneralSetting " +
  '-Filter "TerminalName=\'RDP-Tcp\'").SSLCertificateSHA1Hash; ' +
  "((Get-Item \"Cert:\\LocalMachine\\Remote Desktop\\$t\").GetCertHash('SHA256') | " +
  "ForEach-Object { $_.ToString('X2') }) -join ':'";

/** The command that prints the key's fingerprint on the server: ed25519, ecdsa or rsa, or a certificate's. */
export function fingerprintCommand(type: string | null): string {
  if (isCertificate(type)) return CERTIFICATE_COMMAND;
  let kind = "ed25519";
  if (type?.startsWith("ecdsa-")) kind = "ecdsa";
  else if (type === "ssh-rsa" || type?.startsWith("rsa-")) kind = "rsa";
  return `ssh-keygen -lf /etc/ssh/ssh_host_${kind}_key.pub`;
}

const TAG = /^[a-z0-9][a-z0-9._-]{0,31}$/;

/** The tag as the server stores it, or null when it is not a valid tag. */
export function cleanTag(raw: string): string | null {
  const tag = raw.trim().toLowerCase();
  return TAG.test(tag) ? tag : null;
}

/** The tags with one more; the same array when it is invalid, there already or one too many. */
export function addTag(tags: string[], raw: string): string[] {
  const tag = cleanTag(raw);
  if (tag === null || tags.includes(tag) || tags.length >= MAX_TAGS) return tags;
  return [...tags, tag];
}

/** The accounts with one more at the end, or why it is refused. */
export function addTerminalAccount(accounts: string[], raw: string): string[] | string {
  const account = raw.trim();
  if (!TERMINAL_ACCOUNT_PATTERN.test(account)) {
    return "Use a Linux user name: lowercase letters, digits, dots, dashes and underscores, up to 32.";
  }
  if (account === "root") return "A terminal may not sign in as root.";
  if (accounts.includes(account)) return `${account} is listed already.`;
  if (accounts.length >= MAX_TERMINAL_ACCOUNTS) {
    return `A server allows up to ${MAX_TERMINAL_ACCOUNTS} terminal accounts.`;
  }
  return [...accounts, account];
}

/** Why `raw` cannot be the command account of a server signing in as `username`, or null when it can (or is empty). */
export function checkCommandAccount(raw: string, username: string): string | null {
  const account = raw.trim();
  if (account === "") return null;
  if (!TERMINAL_ACCOUNT_PATTERN.test(account)) {
    return "Use a Linux user name: lowercase letters, digits, dots, dashes and underscores, up to 32.";
  }
  if (account === "root") return "Commands may not run as root.";
  const login = username.trim();
  if (account === login) {
    return `The command account must not be the login account: choose ${login} (the login account) instead.`;
  }
  return null;
}

/** What the dialog starts from: the server, or a new Linux server in the group. */
export function draftOf(server: Server | null, groupId: string): ServerDraft {
  if (server === null) {
    return {
      name: "",
      address: "",
      group_id: groupId,
      os: "linux",
      port: DEFAULT_PORT.linux,
      interval: DEFAULT_INTERVAL,
      role: "",
      tags: [],
      username: DEFAULT_USERNAME,
      terminalAccounts: [],
      vncPort: "",
      commandAccount: "",
    };
  }
  return {
    name: server.name,
    address: server.address,
    group_id: server.group_id,
    os: server.os,
    port: server.port,
    interval: server.metrics_interval_seconds,
    role: server.role ?? "",
    tags: server.tags,
    username: server.connection_settings.username,
    terminalAccounts: server.connection_settings.terminal_accounts,
    vncPort: String(server.connection_settings.vnc_port ?? ""),
    commandAccount: server.connection_settings.command_account ?? "",
  };
}

/**
 * The draft as the API takes it: trimmed, no empty role, tags sorted, a VNC port and a command account only for Linux.
 */
export function bodyOf(draft: ServerDraft): ServerBody {
  const role = draft.role.trim();
  const vncPort = draft.vncPort.trim();
  const commandAccount = draft.commandAccount.trim();
  return {
    name: draft.name.trim(),
    address: draft.address.trim(),
    group_id: draft.group_id,
    os: draft.os,
    port: draft.port,
    metrics_interval_seconds: draft.interval,
    role: role === "" ? null : role,
    tags: [...draft.tags].sort(),
    connection_settings: {
      username: draft.username.trim(),
      terminal_accounts: draft.terminalAccounts,
      vnc_port: draft.os === "linux" && vncPort !== "" ? Number(vncPort) : null,
      command_account: draft.os === "linux" && commandAccount !== "" ? commandAccount : null,
    },
  };
}

/** The fields of the draft that differ from the server, for PATCH. */
export function changesOf(server: Server, draft: ServerDraft): Partial<ServerBody> {
  const body = bodyOf(draft);
  const changes: Partial<ServerBody> = {};
  if (body.name !== server.name) changes.name = body.name;
  if (body.address.toLowerCase() !== server.address.toLowerCase()) changes.address = body.address;
  if (body.group_id !== server.group_id) changes.group_id = body.group_id;
  if (body.os !== server.os) changes.os = body.os;
  if (body.port !== server.port) changes.port = body.port;
  if (body.metrics_interval_seconds !== server.metrics_interval_seconds) {
    changes.metrics_interval_seconds = body.metrics_interval_seconds;
  }
  if (body.role !== server.role) changes.role = body.role;
  if (body.tags.join(" ") !== [...server.tags].sort().join(" ")) changes.tags = body.tags;
  const settings = server.connection_settings;
  if (
    body.connection_settings.username !== settings.username ||
    body.connection_settings.terminal_accounts.join(" ") !== settings.terminal_accounts.join(" ") ||
    body.connection_settings.vnc_port !== (settings.vnc_port ?? null) ||
    body.connection_settings.command_account !== (settings.command_account ?? null)
  ) {
    changes.connection_settings = body.connection_settings;
  }
  return changes;
}

/** The filters held in the address of the Servers page. */
export function filtersFrom(params: URLSearchParams): ServerFilters {
  const tags: string[] = [];
  for (const raw of params.getAll("tag")) {
    const tag = cleanTag(raw);
    if (tag !== null && !tags.includes(tag)) tags.push(tag);
  }
  return { group: params.get("group") || null, tags };
}

/** `path` with the filters as a query (the group under `groupKey`, each tag as `tag`), then `extra`. */
export function withQuery(
  path: string,
  groupKey: string,
  filters: ServerFilters,
  extra: Record<string, string> = {},
): string {
  const params = new URLSearchParams();
  if (filters.group !== null) params.set(groupKey, filters.group);
  for (const tag of filters.tags) params.append("tag", tag);
  for (const [key, value] of Object.entries(extra)) params.set(key, value);
  const query = params.toString();
  return query === "" ? path : `${path}?${query}`;
}

/** The address of the Dashboard or the Servers page showing these filters, then `params`. */
export function addressOf(page: "/" | "/servers", filters: ServerFilters, params: Record<string, string> = {}): string {
  return withQuery(page, "group", filters, params);
}

/** The API path listing the servers that match these filters. */
export function listPath(filters: ServerFilters): string {
  return withQuery("/servers", "group_id", filters);
}
