# Preparing a server for MegooITAdmin

MegooITAdmin signs in to a Linux server as one account, `megoo` by default, never as root. One script,
`megoo-setup.sh`, prepares that account on each server. Test connection on the server page then checks seven
things: the host key, the platform's key, not root, not in `docker`, in the log groups, `megoo-ctl` answers through
sudo, and sudo allows nothing else. An eighth check covers the command account, when the server has one (see
[A command account](#a-command-account)).

## What the script does

Get it from the server page (Platform access → Download megoo-setup.sh) or from the repository
(`backend/app/ssh/megoo-setup.sh`). Both are the same file. Copy it to the server and run it as root:

```sh
sudo sh megoo-setup.sh --from <addresses> --key '<key>' [--user <name>] \
  [--commands-key '<commands key>' [--commands-user <name>]]
sudo sh megoo-setup.sh --check [--user <name>] [--commands-user <name>]
```

- `--from` is the address the server sees the platform under. The platform cannot know it (NAT, several
  interfaces), so you type it. Several addresses or ranges are separated by commas, as in `authorized_keys`.
- `--key` is the platform's public key line. The Platform access card shows the whole command with the key filled
  in, and `make ssh-public-key` prints the key. The executor makes the key at its first start, or takes over the
  older key file, and keeps the private half sealed in the vault: until it has started once, both say the key is
  not made yet. An upgrade keeps the same key, so the servers need nothing new.
- `--user` names another login account. It is never `root`, nor an account with uid 0.
- `--commands-key` and `--commands-user` make a command account: see [A command account](#a-command-account).

A run takes these steps. Each is safe to repeat: a second run changes nothing and prints the same checks.

1. It checks the arguments, root, and the tools and groups it needs before it changes anything.
2. It creates the account when it is missing: a home directory, `/bin/bash`, and no password.
3. It adds the account to `systemd-journal` and `adm`, to read the logs. It removes the account from `docker`, which
   is as strong as root, and says so.
4. It writes `/usr/local/sbin/megoo-ctl` (root, mode 755): the only command the account may run with sudo.
5. It writes `/etc/sudoers.d/megoo-ctl-<user>` (root, mode 440) with `<user> ALL=(root) NOPASSWD:
   /usr/local/sbin/megoo-ctl`. The rule is checked with `visudo -c` first, and a rule that fails is never installed.
6. It writes the account's `~/.ssh/authorized_keys` (mode 600, directory 700) with one line,
   `from="<addresses>" <key>`. The file holds only the platform's key: other keys in it are replaced. The account owns
   `~/.ssh`, so the script writes there as the account (`runuser`), and refuses to run when `~/.ssh` or
   `authorized_keys` is a symbolic link: otherwise the account could have root change another file.
7. With `--commands-key`, it makes the command account (see [A command account](#a-command-account)).
8. It checks all of the above and prints one line per check. It checks the command account whenever it exists.

`--check` runs only step 8 and changes nothing.

The exit code is 0 when the server is ready (`The server is ready.`), 1 when a check failed, and 2 when the script
refused before changing anything (not root, a tool missing, a wrong argument, a symbolic link in `~/.ssh`).

Supported: Linux with systemd, sudo and OpenSSH, such as Debian, Ubuntu and the RHEL family.

The script never:

- installs a package. It stops and says what is missing when `sudo`, `visudo`, `useradd` or the `systemd-journal`
  group is not there;
- changes sshd or the firewall (see below to limit port 22);
- removes other sudo rights of the account, such as the `sudo` or `wheel` group or another file in
  `/etc/sudoers.d`. It reports them as a failed check: remove them yourself and run `--check` again.

## What megoo-ctl allows

`megoo-ctl` version 2 chooses the options of every command itself. A caller chooses a call and a target, never free
options. Anything else is refused with exit 2 before any tool runs. MegooITAdmin calls it as
`sudo -n /usr/local/sbin/megoo-ctl <call>`.

| Call | Runs | Accepts |
|---|---|---|
| `version` | prints `megoo-ctl 2` | nothing else |
| `docker ps` | `docker ps --all --no-trunc --format '{{json .}}'` | nothing else |
| `docker logs <container> [--follow] [--tail <n>] [--since <time>]` | `docker logs --timestamps …` | a number for `--tail`, a timestamp or a duration for `--since` |
| `docker start\|stop\|restart <container>` | the same | one container |
| `ports` | `ss -H -tlnp` | nothing else |
| `files <pid>` | counts the entries of `/proc/<pid>/fd`; exit 3 when the process is gone | one numeric PID |
| `signal <TERM\|KILL\|HUP\|STOP\|CONT> <pid> <start>` | `kill -s <signal> <pid>` | one numeric PID above 1 and its start time; exit 3 when the process is gone or its start time differs |
| `priority <priority> <pid> <start>` | `renice -n <priority> -p <pid>` | -20 to 19, one numeric PID above 1 and its start time; exit 3 as for `signal` |
| `systemctl start\|stop\|restart\|reload\|enable\|disable <unit>` | `systemctl --no-pager --no-ask-password <verb> -- <unit>` | one unit of letters, digits and `:_.@-`, ending in `.service`, `.socket` or `.timer` |

A container is a name or an id: it starts with a letter or a digit and holds only letters, digits and `_.-`.
A start time is field 22 of `/proc/<pid>/stat`, in clock ticks since boot. `signal` and `priority` read it again as
root just before they act, so a PID the kernel has given to another process is never touched.

Version 2 replaced version 1's `kill` and `renice`, which took several PIDs and checked no start time. A server set
up earlier keeps version 1 until the setup script runs on it again: run it again to use process actions and to see
open ports and open files. Until then Test connection reports `megoo-ctl` as missing or out of date.

## A command account

`megoo` may run only `megoo-ctl` with sudo. A command account lets an approved command do more: it is a second
account, `megoo-run` by default, that sudo allows everything without a password. **It is root on that server:**
whoever gets a command approved there acts as root, and so does anyone who breaks into the executor. Make one only
on a server where approved commands need it.

Its `authorized_keys` holds only the commands key, a second key that only the executor holds and uses for nothing
else, accepted only from the `--from` addresses. The platform's key does not sign in to it. `make ssh-commands-key`
prints the commands key. Add the account with the same run that prepares `megoo`:

```sh
sudo sh megoo-setup.sh --from <addresses> --key '<key>' --commands-key '<commands key>' [--commands-user <name>]
```

The script then creates the account without a password, adds it to `systemd-journal` and `adm`, removes it from
`docker`, writes its `~/.ssh/authorized_keys` as the account (as in step 6), and writes
`/etc/sudoers.d/megoo-run-<name>` (root, mode 440) with `<name> ALL=(ALL) NOPASSWD: ALL`, checked with `visudo -c`.
It refuses, before any change, a command account without `--from`, a key that is not one public key line, the
platform's key as the commands key, `root`, an account with uid 0, the login account, and a symbolic link in its
`~/.ssh`. `megoo`'s own sudo rule does not
change: it still allows only `megoo-ctl`.

`--check` checks the command account whenever it exists (`megoo-run`, or the one `--commands-user` names): not root,
not in `docker`, one key limited with `from=` that is not the platform's key, and sudo allows it everything. A
command account that `--commands-user` names but that does not exist fails the check.

Then choose the account under Edit → Commands run as on the server page, and press Test connection. Its eighth
check, Command account, signs in as that account with the commands key and runs `sudo -n true`. It passes when both
work, fails when the account refuses the key or sudo asks for a password, and is not run while commands run as the
login account.

To remove it, as root on the server (for another name, use it in both commands):

```sh
sudo userdel -r megoo-run
sudo rm /etc/sudoers.d/megoo-run-megoo-run
```

## Terminal accounts

Terminals are off until the Owner or an Admin of the server's group adds accounts under Edit → Terminal accounts.
A person with Connect SSH then picks one of them when connecting, and the platform signs in as that account with
its own key.

To authorize the platform's key for another account, as root on the server:

1. Print the key: `make ssh-public-key` on the platform (it is also on the Platform access card).
2. Create the account's `~/.ssh` with mode 0700, owned by the account:

   ```sh
   sudo install -d -m 0700 -o <user> -g <user> ~<user>/.ssh
   ```

3. Append the key to `~<user>/.ssh/authorized_keys` (mode 0600, owned by the account), accepted only from the
   platform's address:

   ```
   from="<platform address>" <the line make ssh-public-key printed>
   ```

4. If sshd uses `AllowUsers`, add the account to it and reload sshd.

Without the key, the terminal ends with "The server refused the platform's key for this account."

`megoo` can be added too, but anyone with Connect SSH then gets the `megoo-ctl` commands through sudo, also people
without Manage processes. Prefer a separate account.

Each group's Remote access policy (Settings → Server groups → Remote access, the Owner) applies to everyone, the
Owner too:

- **Reason**: the person must say why before the terminal opens.
- **Code**: an authenticator code, then no code for 10 minutes on that group in that browser.
- **Hours**: days and times in the group's time zone. They refuse new sessions only; an open terminal stays open.
- **Idle timeout**: a terminal closes after this many minutes without typing, 15 by default (1 to 240).

Each open and close is in the audit log with the reason, the address and the duration.

Known limit: a shell can add its own key to the account's `authorized_keys`. Limiting port 22 to the platform's
address (below) prevents its use. Short-lived per-session certificates will remove it later.

## Limit SSH to the platform's address

The script accepts the platform's key only from `--from`, but other accounts can still sign in from anywhere.
Close port 22 to every other address in the firewall too.

Before you close it, keep a way back in: a console from your provider, or another address you allow as well.

With ufw (Debian, Ubuntu):

```sh
sudo ufw allow from <addr> to any port 22 proto tcp
sudo ufw deny 22/tcp
```

Remove any earlier rule that allows SSH from everywhere (`sudo ufw status numbered`, then `sudo ufw delete <n>`).

With firewalld (the RHEL family):

```sh
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="<addr>" port port="22" protocol="tcp" accept'
sudo firewall-cmd --permanent --remove-service=ssh
sudo firewall-cmd --reload
```

In a cloud security group: one inbound rule for TCP 22 from `<addr>/32`, and no other rule for port 22.

## Windows servers

A Windows server's desktop opens in the browser over RDP, through `guacd`. The platform signs in with a desktop
account's password, always with Network Level Authentication (NLA): a server without NLA fails with "desktop
error", and there is no weaker fallback. Run these in an elevated PowerShell on the server.

1. Enable Remote Desktop with NLA:

   ```powershell
   Set-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' -Name fDenyTSConnections -Value 0
   Set-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp' -Name UserAuthentication -Value 1
   Enable-NetFirewallRule -DisplayGroup "Remote Desktop"
   ```

2. Allow TCP 3389 only from the platform's address (before you do, keep a way back in, such as a console from your
   provider):

   ```powershell
   Set-NetFirewallRule -DisplayGroup "Remote Desktop" -RemoteAddress <addr>
   ```

   In a cloud security group: one inbound rule for TCP 3389 from `<addr>/32`, and no other rule for port 3389.

3. Register the server with the OS Windows and port 3389, then pin its certificate. The certificate dialog fetches
   the RDP certificate and shows its SHA-256 fingerprint, and the PowerShell line to read it on the server:

   ```powershell
   $t = (Get-CimInstance -Namespace root\cimv2\TerminalServices -ClassName Win32_TSGeneralSetting -Filter "TerminalName='RDP-Tcp'").SSLCertificateSHA1Hash; ((Get-Item "Cert:\LocalMachine\Remote Desktop\$t").GetCertHash('SHA256') | ForEach-Object { $_.ToString('X2') }) -join ':'
   ```

   Compare the two, then pin. Before every desktop the platform reads the certificate again and compares it with
   the pin, and `guacd` refuses any other certificate too.

4. Add a desktop account on the server page (Desktop accounts → Add account): a user name, a domain for a domain
   account, and its password. Use a dedicated local or domain user that is allowed to sign in through Remote
   Desktop (the Remote Desktop Users group), not an administrator's own account.

Windows renews its self-signed RDP certificate about every 6 months. The new certificate no longer matches the
pin: the server's desktops are blocked, and `server.host_key_mismatch` is in the audit log, until the Owner or the
group's Admin compares the new fingerprint with the PowerShell line and accepts it, or keeps the pinned one.

Known gap: NLA against a real Windows server, the shared drive inside Windows and the clipboard over RDP are tested
only against the fake desktop. Check them on a real Windows server before relying on them.

## VNC on Linux

A Linux server can offer its desktop over VNC. Run a VNC server (for example x11vnc or TigerVNC) that:

- listens only on a private address the platform reaches, never on a public one, and accepts only the platform's
  address in the firewall;
- asks for a password. Add it on the server page as a desktop account, with the user name only when the VNC
  server asks for one.

Then set the server's VNC port (Edit → VNC port, 5900 usually). An empty VNC port means no desktop over VNC.

VNC is not encrypted and the platform cannot verify the server: anyone on the path between `guacd` and the server
can read the screen and the password. Use it only on a network you trust.

## What the collector runs

Once the server's host key is pinned, the collector signs in as the login account and keeps one channel open
running `sh -s <interval>`, with `backend/app/collector/script.sh` sent on stdin, so nothing is installed on the
server. `<interval>` is the server's sampling interval, 1 to 10 seconds (5 by default).

- Every interval it reads `/proc/uptime`, `/proc/stat`, `/proc/loadavg`, `/proc/meminfo`, `/proc/net/dev`,
  `/proc/diskstats` and `/proc/mounts`, runs `df -kP` and `df -iP` on local filesystems only (so a hung network
  mount cannot stall it), and prints one JSON line.
- It uses no sudo and writes no file. It ends by itself when the connection closes.
- It signs in from the same address as the backend, so `--from` does not change.
- To see it on the server: `ps -u megoo -o pid,args`.
- It needs Linux 3.14 or later, for `MemAvailable` in `/proc/meminfo`.

### Slow checks

The collector also runs seven short read-only scripts from `backend/app/collector/checks/`. Each is sent on stdin to
`sh -s` on a second channel of the same connection, one at a time. Nothing is installed and no file is written,
and every command is bounded with `timeout`.

| Check | Every | What it runs |
|---|---|---|
| Containers | 30 s | `sudo -n /usr/local/sbin/megoo-ctl docker ps`, the only sudo call. It works the same on `megoo-ctl` version 1 and version 2. |
| Top processes | 30 s | Reads `/proc/<pid>/stat` twice, one second apart, and runs `ps -e -o pid=,user:32=,rss=,comm=` (names only, never command lines). |
| Services | 60 s | `systemctl list-units --type=service --all --plain --no-legend --no-pager` |
| Failed logins | 5 min | `journalctl -q --no-pager -o cat --since=-24h -t sshd -t sshd-session`, counted with awk on the server: only counts and source addresses leave it, never user names. |
| Pending updates | 60 min | `apt-get -s -o Debug::NoLocking=1 upgrade`, or `dnf check-update -C -q` and `dnf updateinfo -C -q list --security`. dnf answers only from its cache; it never downloads. |
| Certificates | 6 h | `openssl s_client` to 127.0.0.1 on ports 443, 465, 636, 853, 993, 995, 5671, 6443, 8443, 8883 and 9443, 5 seconds each, with the server's registered host name as SNI. |
| System | 60 min | Reads `/etc/os-release`, `/proc/meminfo`, `/proc/net/tcp` and `/proc/net/tcp6`, and runs `uname`, `getconf _NPROCESSORS_ONLN`, `df -kP /` and `df -kPl` without in-memory, overlay and image filesystems. Only the OS, the kernel, the CPU count, the memory, the disk sizes and the listening TCP ports leave the server. |

- The certificate check needs `openssl` on the server. A check whose tool is missing shows "Not available".
- Podman containers are not discovered yet.
- The checks run on a second channel. With `MaxSessions 1` in `sshd_config`, sshd refuses it and every check shows
  "Could not be checked" while the metrics still work. Leave `MaxSessions` at its default (10), or at least 2.
- The checks also appear in `ps -u megoo -o pid,args`, as `sh -s`.

## What the logs worker runs

While someone watches a server's logs, the `logs` worker signs in as the login account and runs one command per
source, each on a channel of its own. Every command runs under a fixed `sh -c` wrapper named `megoo-follow`, which
ends the command when its channel closes, so nothing stays on the server, not even a quiet `tail -F`. Nothing is
installed and no file is written.

| Source | What it runs |
|---|---|
| Journal | `journalctl --no-pager -f -o json --output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,SYSLOG_IDENTIFIER -n 200`, plus `-u <unit>`, `-p <n>` (0 emerg to 7 debug) and `-b` when the viewer filters by unit, priority or this boot. |
| File | `sh -c 'test -f "$1" && test -r "$1" \|\| exit 66; exec tail -n 200 -F -- "$1"' megoo-file <path>`: a read check, then `tail -n 200 -F -- <path>`. |
| Container | `sudo -n /usr/local/sbin/megoo-ctl docker logs <id> --follow --tail 200` |

- The journal needs `megoo` in `systemd-journal` and systemd 236 or later, for `--output-fields`.
- A file needs `megoo` in `adm`, or a file it may read. A file it cannot read ends with "not_readable".
- Containers use `megoo-ctl docker logs`, which works the same on `megoo-ctl` version 1 and version 2.
- A server runs at most 8 sources, over one connection that closes with its last source. Each source is a channel,
  so leave `MaxSessions` in `sshd_config` at its default (10). With `MaxSessions 1` a second source ends with
  "ssh_error".
- To see them on the server: `ps -u megoo -o pid,args`.

While someone has the Add source dialog open, the worker also lists, once per dialog and at most every 15 seconds,
on the same connection:

| Listing | What it runs |
|---|---|
| Units | `timeout 10 systemctl list-units --type=service --all --plain --no-legend --no-pager` |
| Files | `timeout 10 sh -c 'LC_ALL=C; export LC_ALL; IFS=; for p in "$@"; do for f in $p; do test -f "$f" && test -r "$f" && printf "%s\n" "$f"; done; done; exit 0' megoo-files <pattern>…`: the shell expands each of the group's patterns and prints the regular files `megoo` can read. |

- Only the group's stored patterns reach the command, never typed text.
- A server without `systemctl` or `timeout` lists nothing, and the person types the name.
- A listing needs nothing installed and writes no file.

While someone has a server's Processes tab open, the worker also reads its process table, on the same connection:

| Read | When | What it runs |
|---|---|---|
| Process feed | every 2 seconds, while at least one person watches | `sh -s 2`, with a read-only script on stdin: it reads `/proc/<pid>/stat` and `/proc/<pid>/cgroup`, runs `ps -e -ww -o pid=,user:32=,rss=,nlwp=,ni=,args=` and prints one sample. It needs no privilege and writes nothing. |
| Open ports | on request, when the person opens a process's details | `sudo -n /usr/local/sbin/megoo-ctl ports` |
| Open files | on request, with the open ports | `sudo -n /usr/local/sbin/megoo-ctl files <pid>` |

- One feed serves everyone who watches the server. It stops 5 seconds after the last viewer leaves, so the script
  ends with its channel.
- The feed never reads a process's environment. The details calls need `megoo-ctl` version 2. On version 1 the table
  still works, without open ports and open files.
- A server without `ps` has no feed: it ends at once with "not_available".

### Before an action

Before an action on a process (End, Kill, HUP, STOP, CONT or Change priority), the backend reads the process as the
server's account. It runs `sh -s <pid>` with a read-only script on stdin. The script prints `/proc/<pid>/stat` and
the process's account, then the account of each ancestor: its parent, that parent's parent, and so on. It reads at
most 64 of them and stops at PID 1. It needs no privilege, writes nothing and never reads a command line or an
environment.

The action is refused when the process is gone, when its start time differs from the one the person's table showed,
or when it is protected. A process is protected when it is PID 1, a kernel thread or `sshd`, or when it or any of its
ancestors runs as the server's account. That last rule covers what a platform session runs through
`sudo megoo-ctl`, such as a live container log. The group's protected names are protected too. Only then does the
backend call `megoo-ctl signal` or `priority`, which checks the start time again as root.

### Units and containers

While someone has a server's Services tab, or its Containers tab with View processes, open and visible, the worker
lists the server's units or containers every 5 seconds, on the same connection. A listing is shared for 2 seconds by
everyone who asks, a server runs at most 4 at once, and each ends after 20 seconds.

| Read | What it runs |
|---|---|
| Units | `sh -s`, with a read-only script on stdin: `timeout 10 systemctl show --no-pager --property=… -- '*.service'` and `timeout 10 systemctl list-unit-files --type=service --no-legend --no-pager` |
| Containers | `sh -s`, with a read-only script on stdin: `sudo -n /usr/local/sbin/megoo-ctl docker ps`, then each container's CPU time and memory from its cgroup under `/sys/fs/cgroup` (`system.slice/docker-<id>.scope/` or `docker/<id>/` on cgroup v2, and the two cgroup v1 places) |
| A unit's log lines | `timeout 10 journalctl --no-pager -o json --output-fields=… -n 20 -u <unit>`, when someone with View logs opens the unit's details |

Before an action on a unit or a container, the backend runs the process feed's script once (`sh -s once`) to read
its members: the processes whose cgroup lies under the unit's or the container's. The action is refused when one of
them is protected, under the same rules as a process, or when they cannot be read. Only then does it call:

| Action | What it runs |
|---|---|
| Start, Stop, Restart, Reload, Enable or Disable a unit | `sudo -n /usr/local/sbin/megoo-ctl systemctl <verb> <unit>` |
| Start, Stop or Restart a container | `sudo -n /usr/local/sbin/megoo-ctl docker <verb> <id>` |

- None of this changes `megoo-ctl`: it stays at version 2, and version 1 has the same calls, so no server needs the
  setup script again.
- A listing needs nothing installed and writes no file. A server without `systemctl` lists no units.
- CPU and memory show a dash for a container whose cgroup is in none of the four places.

## What the executor runs

An approved command runs as the server's command account when it has one, signed in with the commands key, and as
its login account otherwise, which may run only `megoo-ctl` with sudo. The executor runs
`timeout -k 5 <seconds> bash --noprofile --norc -s`, or `timeout -k 5 <seconds> sh -s` on a server without bash.
It writes the `export` lines and then the command to that shell's stdin, so the values never appear in a command
line or in a shell history.

- The server needs `timeout` (coreutils).
- Nothing is installed and the executor writes no file for a command. The command itself may.
- An approved file write reads the file, applies the exact edits only if each old text is found once, writes the
  result to a temporary file beside it that keeps its owner and mode, and renames it over the file, only if the file
  still holds what was read. With `as_root` both run under `sudo -n`, which only a command account allows.
- A command that passes a value as an argument, such as `mysqldump -p"$DB_PASSWORD"`, shows the value in `ps` while
  it runs. The executor cannot prevent that: the admin who approves the command is the control.

## Run it again

Run the script again, with the same `--from` and `--key`:

- after a MegooITAdmin upgrade that raises `megoo-ctl`'s version. Test connection then says
  `megoo-ctl is missing or out of date.`;
- after the platform gets a new key. The script replaces the old key in `authorized_keys`.

## Remove the setup

```sh
sudo rm /etc/sudoers.d/megoo-ctl-megoo /usr/local/sbin/megoo-ctl
sudo userdel -r megoo
```

For another account, use its name in the sudoers file and in `userdel`.

## Checklist for a real server

The Owner prepares one real test server by hand (agents never connect to a managed server):

1. Download `megoo-setup.sh` from the Platform access card and copy it to the server.
2. Run the command from the card with the platform's address as `--from`, and see `The server is ready.`
3. Register the server, then pin its host key after comparing the fingerprint
   (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`).
4. Press Test connection: seven checks pass, and Command account is not run.
5. Run `sudo sh megoo-setup.sh --check` on the server once more: it still says `The server is ready.`
6. Authorize the key for a terminal account (see [Terminal accounts](#terminal-accounts)), add it under Edit →
   Terminal accounts, press Connect and see a shell; the audit log shows the session's open and close.
