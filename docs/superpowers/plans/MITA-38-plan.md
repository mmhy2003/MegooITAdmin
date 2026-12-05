# MITA-38 plan: close the protection gap and prove process actions end to end

**Goal.** Nobody can act on a process that a platform session runs as root. `make test-security` proves PID reuse with a real replacement. A stack test proves that an admin ends a runaway process through Caddy.

**Architecture.** `protection_of` gets one more input: `ancestors`, the accounts that run the process's ancestors. Its platform rule becomes "the process's account, or one of its ancestors' accounts, is the platform account". The feed worker builds that input from the sample it already has: a map from PID to (parent, account), walked once per sample with memoisation. The action route reads the input from an extended `target.sh`, which prints at most 64 ancestor accounts after its two current lines. For the tests, the fake server gets a Perl helper, `start-with-pid`, that calls `clone3` with `set_tid`. Only the backend tests' fake server gets `SYS_ADMIN`.

All backend commands below run from `backend/`.

## File map

| File | Change |
|---|---|
| `tools/fake-server/start-with-pid` | **new**. Perl helper: starts a command with an exact PID (Appendix A) |
| `tools/fake-server/Dockerfile` | copy and chmod `start-with-pid` with the other scripts in `/usr/local/bin/` |
| `tools/fake-server/docker-compose.test.yml` | `cap_add: [SYS_ADMIN]`, with a comment |
| `backend/tests/processes_helpers.py` | add `freed`, `start_with_pid`, `replaced`, `platform_session`, `end_session` (Appendix B) |
| `backend/tests/processes/test_fake_server_pids.py` | **new**. Proves the helper on this host |
| `backend/tests/security/test_server_setup.py` | megoo-ctl exits 3 after a real replacement |
| `backend/app/processes/target.sh` | also prints the ancestors' accounts (Appendix C) |
| `backend/app/processes/parse.py` | `MAX_ANCESTORS = 64`, `Target.ancestors`, `parse_target` reads them |
| `backend/app/processes/actions.py` | `TARGET_OUTPUT` comment; passes `target.ancestors` |
| `backend/tests/processes/test_process_parse.py` | ancestors parsed and capped |
| `backend/tests/processes/test_process_target_script.py` | **new**. `target.sh` against the fake server |
| `backend/app/processes/protection.py` | `ancestors` input, `ancestor_accounts()` (Appendix D) |
| `backend/app/processes/worker/feed.py` | `_take` passes each row's ancestor accounts |
| `backend/tests/processes/test_process_protection.py` | the rule with ancestors; `ancestor_accounts` |
| `backend/tests/processes/test_process_running_feed.py` | a platform session's root rows carry the lock |
| `backend/tests/security/test_process_actions.py` | real PID-reuse test (replaces the simulated one); platform-session refusal |
| `backend/tests/test_stack.py` | `test_the_owner_ends_a_runaway_process_through_caddy` (Appendix E) |
| `frontend/src/lib/processes/format.ts` + `__tests__/format.test.ts` | new `platform` text |
| `docs/server-setup.md`, `README.md`, `AGENTS.md` | what an action reads; the built-in protected processes; the suite list |

## Steps

### 1. Fake server: start a process with a chosen PID, and prove a real replacement

**Files:** new `tools/fake-server/start-with-pid` (Appendix A, mode 0755), `tools/fake-server/Dockerfile`, `tools/fake-server/docker-compose.test.yml`, `backend/tests/processes_helpers.py` (Appendix B: `freed`, `start_with_pid`, `replaced`), new `backend/tests/processes/test_fake_server_pids.py`, `backend/tests/security/test_server_setup.py`.

- Dockerfile: add `start-with-pid` to the line `COPY entrypoint.sh authorize-key swap-host-key /usr/local/bin/` and to the `chmod 0755` line after it. Add one line to the image's comment block: start-with-pid needs CAP_SYS_ADMIN, which only the test compose file grants.
- `docker-compose.test.yml`, under `fake-server`:
  ```yaml
      # start-with-pid gives a new process the PID an ended one held (clone3 with set_tid), for the PID-reuse tests
      # (PRD 16.1). That call needs CAP_SYS_ADMIN, and Docker's seccomp profile allows clone3 only with it. The fake
      # server stands in for a whole machine, whose root holds every capability; megoo is not root and gains nothing.
      cap_add:
        - SYS_ADMIN
  ```
  Do not touch `docker-compose.stack.yml`.

**Tests first**
- `test_fake_server_pids.py`, with the docstring "The fake server's start-with-pid (tools/fake-server): B really gets the PID A held." It holds `test_a_new_process_gets_the_pid_an_ended_one_held(fake_server)`: `pid, start_a, start_b = replaced(fake_server)`. Assert `ps(fake_server, pid, "comm") == "perl"`, `alive(...)` and `start_b != start_a`. Kill B in `finally`.
- `test_server_setup.py`: `test_a_pid_given_to_another_process_exits_3_and_leaves_it_alone(fake_server)`. Import `replaced`, `alive` and `kill` from `processes_helpers`. Run `fake_server.ctl("signal", "KILL", str(pid), str(start_a))`: expect exit 3, stderr `f"megoo-ctl: process {pid} is gone or changed\n"`, and B alive. Kill B in `finally`.

Run: `megoocolab-runner services run test -- uv run pytest tests/processes/test_fake_server_pids.py tests/security/test_server_setup.py`. Before the helper exists: `start-with-pid` is not found. After: pass.

**Gate.** If `clone3` is refused (EPERM, ENOSYS, EINVAL) with `SYS_ADMIN` on this host, try the design's fallback: a small C program built in a Dockerfile stage. If that is refused too, **stop**, record the error, and escalate to the human before any other step. The design requires it.

Commit: `test(fake-server): start a process with the PID an ended one held`

### 2. target.sh reads the target's ancestors

**Files:** `backend/app/processes/target.sh` (Appendix C), `backend/app/processes/parse.py`, `backend/app/processes/actions.py` (only the `TARGET_OUTPUT` comment: "one stat line, an account name and up to 64 ancestors' accounts"; 8192 still fits), `backend/tests/processes/test_process_parse.py`, new `backend/tests/processes/test_process_target_script.py`, `backend/tests/processes_helpers.py` (Appendix B: `platform_session`, `end_session`).

parse.py:
- `MAX_ANCESTORS = 64  # target.sh prints at most this many ancestors`
- `Target` gains `ancestors: tuple[str, ...] = ()`, documented as "the accounts of its ancestors, nearest first".
- `parse_target`, last line: `ancestors=tuple(_clean(line) for line in lines[2:] if line)[:MAX_ANCESTORS]`. Update its docstring.

**Tests first**
- `test_process_parse.py`: `test_a_target_carries_its_ancestors_nearest_first`: stat + `"root\n"` + `"root\nmegoo\n"` gives `ancestors == ("root", "megoo")`. `test_a_target_keeps_at_most_64_ancestors`: 70 lines give 64. Update the existing equality test to expect `ancestors=()`.
- `test_process_target_script.py`, docstring "target.sh on the fake server: the target, then its ancestors' accounts." The helper `read(fake_server, name, pid)` signs in with `pinned_server` + `open_connection(server, actor=Actor.system("test"), source=None)`, as `test_process_feed_script.py` does. It runs `client.run_script(conn, TARGET_SCRIPT, [str(pid)], timeout=TARGET_TIMEOUT, max_output=TARGET_OUTPUT)`, with these imported from `app.processes.actions`. It asserts exit 0 and returns `parse_target(result.output)`.
  - `test_the_root_processes_of_a_platform_session_have_megoo_above_them`: `shell, root = platform_session(fake_server)`. For each PID in `root`, `ancestors[-1] == "megoo"` and `set(ancestors[:-1]) == {"root"}`. Then `end_session` in `finally`.
  - `test_a_process_under_pid_1_has_no_ancestors`: `start_process(fake_server)` (it is reparented to PID 1) gives `ancestors == ()`. Kill it in `finally`.
  - `test_a_gone_process_exits_3`: a free PID (`replaced` is not needed: use `2**22 - 1`) gives exit status 3.

Run: `megoocolab-runner services run test -- uv run pytest tests/processes/test_process_parse.py tests/processes/test_process_target_script.py tests/processes/test_process_actions_api.py`. Before the change: the ancestor asserts fail. After: pass.

Commit: `feat(processes): read the accounts of a target's ancestors before an action`

### 3. The platform rule follows the parents, in the table and in the refusal

**Files:** `backend/app/processes/protection.py` (Appendix D), `backend/app/processes/worker/feed.py`, `backend/app/processes/actions.py`, `backend/tests/processes/test_process_protection.py`, `backend/tests/processes/test_process_running_feed.py`.

- `feed.py` `_take`: before `protect`, build `accounts = ancestor_accounts({raw.pid: (raw.ppid, raw.user) for raw in sample.procs})`. `protect` passes `ancestors=accounts.get(raw.pid, frozenset())`. Import `ancestor_accounts`.
- `actions.py`: pass `ancestors=target.ancestors` to `protection_of`. Update the module docstring: the route reads the process and its ancestors. The order of the checks does not change.

**Tests first**
- `test_process_protection.py`: the helper gains `ancestors=()`. New tests:
  - `test_a_process_under_the_platform_account_is_protected`: `user="root", ancestors=("root", "megoo")` gives `platform`.
  - `test_ancestors_of_other_accounts_protect_nothing`: `("root", "www-data")` gives None.
  - `test_the_rule_order_holds_with_ancestors`: `pid=1` with megoo ancestors gives `pid_1`; `name="sshd-session"` gives `sshd`; a group name with megoo ancestors gives `platform`.
  - `ancestor_accounts`: a chain 1←10←20←30 (users root, megoo, root, root) gives `{1: ∅, 10: {root}, 20: {root, megoo}, 30: {root, megoo}}`. A parent missing from the map ends the chain. A loop (5→6→5) terminates and gives each the other's account. A 3,000-deep chain finishes (no recursion).
- `test_process_running_feed.py`: `test_a_platform_sessions_root_processes_are_locked_as_platform`. Start `platform_session` and a `sleeper` before `running(...)`. Each root PID's row has `protected == "platform"`, and the sleeper's row has None. `end_session` and kill in `finally`.

Run: `megoocolab-runner services run test -- uv run pytest tests/processes/test_process_protection.py tests/processes/test_process_running_feed.py tests/processes/test_process_actions_api.py tests/security/test_process_actions.py`. Before: the new tests fail. After: all pass. The existing action tests must still pass, which proves the rule does not protect too much.

Commit: `feat(processes): protect what a platform session runs as root`

### 4. Security suite: a real PID reuse and the platform session

**File:** `backend/tests/security/test_process_actions.py`.

- Delete `test_a_pid_with_another_processes_start_time_is_refused` and its comment. Add `test_a_process_replaced_under_the_same_pid_is_refused` (PRD 16.1): `pid, start_a, _ = replaced(fake_server)`. POST `route(server.id, pid, "signal")` with `{"start": start_a, "signal": "KILL"}`. Expect `(409, {"detail": "pid_reused"})`, B alive and `ctl_calls == []`. The single failure event's `result_detail == {"pid": pid, "start": start_a, "name": "perl", "user": "root", "signal": "KILL", "result": "pid_reused"}`. Kill B in `finally`.
- Add `test_a_root_process_inside_a_platform_session_is_protected`: `platform_session`. For each root PID, `signal` KILL and `priority` 10 each answer `(409, {"detail": "protected"})`. Every PID is still alive, `ctl_calls == []`, and every failure event of `processes.signal_sent` and `processes.priority_changed` has `protection == "platform"`. `end_session` in `finally`.
- Update the module docstring: "a process replaced under the same PID", and "what a platform session runs as root".

Run: `megoocolab-runner services run test -- uv run pytest tests/security/test_process_actions.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py`. Expect a pass, since steps 1 to 3 built the behaviour.

Commit: `test(security): a real PID replacement and a platform session's root processes are refused`

### 5. Stack: the owner ends a runaway process through Caddy

**File:** `backend/tests/test_stack.py`. Add Appendix E right after `test_a_live_labelled_process_table_through_caddy`.

Run: `megoocolab-runner services run stack -- uv run pytest -m stack -k process`. Both process stack tests must pass. Stack tests are coverage tests: if this one fails, fix the code, not the test.

Commit: `test(stack): the owner ends a runaway process through Caddy`

### 6. The lock's text and the documentation

- `frontend/src/lib/processes/format.ts`: `platform: "Runs as MegooITAdmin's own account, or inside one of its sessions."`. Update `__tests__/format.test.ts` to match, test first.
- `docs/server-setup.md`: after the process-feed table and its bullets (before "## Run it again"), add a part "Before an action" (Appendix F).
- `README.md`: after the "Process tables are never stored" bullet (near line 306), add the bullet: "- Protected processes refuse every action: PID 1, kernel threads, `sshd`, the platform account's own processes and what its sessions run as root, such as a live container log, and the names a group adds."
- `AGENTS.md` line 60: put `process-actions` in the list after `server-setup`.

Run, from `frontend/`: `npx vitest run src/lib/processes src/components/servers/processes`, `npx tsc --noEmit` and `npx eslint src/lib/processes/format.ts src/lib/processes/__tests__/format.test.ts`. Expect a fail before the text change and a pass after.

Commit: `docs(processes): what an action reads, and the platform sessions' lock`

## Appendix A: `tools/fake-server/start-with-pid`

```perl
#!/usr/bin/perl
# start-with-pid <pid> <command> [<argument>...]: starts the command as a process with exactly this PID, in a session
# of its own with no input or output, and prints the PID. The tests use it to give a new process the PID an ended one
# held (PRD 16.1). It calls clone3 with set_tid, which needs CAP_SYS_ADMIN: only the fake server of the backend tests
# has it (docker-compose.test.yml). Exit 1 with the kernel's reason when the call is refused, 2 on a bad call.
use strict;
use warnings;
use POSIX ();

my ($pid, @command) = @ARGV;
unless (defined $pid && $pid =~ /\A[0-9]+\z/ && @command) {
    print STDERR "usage: start-with-pid <pid> <command> [<argument>...]\n";
    exit 2;
}
my $SYS_clone3 = 435;  # the same number on x86_64 and aarch64
my $SIGCHLD = 17;
my $tid = pack("l", $pid);
# struct clone_args, size version 2 (88 bytes): flags, pidfd, child_tid, parent_tid, exit_signal, stack, stack_size,
# tls, set_tid (a pointer to the PID), set_tid_size, cgroup. A zero stack: the child goes on on a copy of ours.
my $args = pack("Q11", 0, 0, 0, 0, $SIGCHLD, 0, 0, 0, unpack("Q", pack("p", $tid)), 1, 0);
my $child = syscall($SYS_clone3, $args, length $args);
if ($child < 0) {
    print STDERR "start-with-pid: clone3: $!\n";
    exit 1;
}
if ($child == 0) {
    POSIX::setsid();
    open STDIN, "<", "/dev/null";
    open STDOUT, ">", "/dev/null";
    open STDERR, ">", "/dev/null";
    exec { $command[0] } @command;
    POSIX::_exit(127);
}
print "$child\n";
```

## Appendix B: helpers added to `backend/tests/processes_helpers.py`

```python
def freed(fake_server, pid: int) -> bool:
    """Waits up to 5 s until no process holds this PID, not even a zombie."""
    deadline = time.monotonic() + 5
    while fake_server.exec("test", "-e", f"/proc/{pid}").returncode == 0 and time.monotonic() < deadline:
        time.sleep(0.05)
    return fake_server.exec("test", "-e", f"/proc/{pid}").returncode != 0


def start_with_pid(fake_server, pid: int, *command: str) -> None:
    """Starts the command as root with exactly this PID (tools/fake-server/start-with-pid)."""
    started = fake_server.exec("start-with-pid", str(pid), *command)
    assert started.returncode == 0, started.stderr
    assert int(started.stdout.strip()) == pid


def replaced(fake_server) -> tuple[int, int, int]:
    """A real replacement (PRD 16.1): process A (`sleep`) starts and ends, then B (`perl`, sleeping) gets its PID.
    Returns the PID, A's start time and B's. The caller kills B."""
    pid = start_process(fake_server)
    start_a = start_of(fake_server, pid)
    kill(fake_server, pid)
    assert freed(fake_server, pid), f"PID {pid} is still taken"
    start_with_pid(fake_server, pid, "perl", "-e", "sleep 300")
    return pid, start_a, start_of(fake_server, pid)


def platform_session(fake_server) -> tuple[int, list[int]]:
    """A platform session's live container log: a shell of megoo's runs `sudo -n megoo-ctl docker logs web --follow`
    and waits for it. Returns the shell's PID and the PIDs of the root processes under it (sudo, and the docker stub's
    tail -F), once tail runs."""
    shell = start_process(fake_server, "sh -c 'sudo -n /usr/local/sbin/megoo-ctl docker logs web --follow; :'",
                          user="megoo")
    deadline = time.monotonic() + 5
    while True:
        table = fake_server.exec("ps", "-e", "-o", "pid=,ppid=,user:32=,comm=").stdout.split("\n")
        procs = [line.split() for line in table if line.strip()]
        below, todo = [], [shell]
        while todo:
            parent = todo.pop()
            children = [p for p in procs if int(p[1]) == parent]
            below += children
            todo += [int(p[0]) for p in children]
        if any(p[3] == "tail" for p in below):
            assert {p[2] for p in below} == {"root"}, below
            return shell, [int(p[0]) for p in below]
        assert time.monotonic() < deadline, f"no tail under {shell}: {below}"
        time.sleep(0.1)


def end_session(fake_server, shell: int, root: list[int]) -> None:
    for pid in [*root, shell]:
        kill(fake_server, pid)
```

## Appendix C: `backend/app/processes/target.sh`

Update the header comment. After the account line, the script prints the account of each ancestor, nearest first. It stops after 64, at PID 1 or 0, or at the first ancestor it cannot read; PID 1 itself is not printed. It still needs no privilege and writes nothing.

```sh
p=$1; case $p in ''|*[!0-9]*) exit 2 ;; esac
stat=$(cat /proc/$p/stat 2>/dev/null) || exit 3
user=$(ps -o user:32= -p "$p" 2>/dev/null) || exit 3
printf '%s\n%s\n' "$stat" "$user"
# The fields after the name (which may hold ") ") start with the state, then the parent's PID.
s=$stat n=0
while [ "$n" -lt 64 ]; do
  set -- ${s##*") "}
  q=$2
  case $q in ''|*[!0-9]*|0|1) break ;; esac
  s=$(cat /proc/$q/stat 2>/dev/null) || break
  u=$(ps -o user:32= -p "$q" 2>/dev/null) || break
  printf '%s\n' "$u"
  n=$((n + 1))
done
exit 0
```

## Appendix D: `backend/app/processes/protection.py`

Module docstring: "…and the platform's own account, with everything that runs under one of its processes (a platform session's `sudo megoo-ctl`)…".

```python
from collections.abc import Collection, Mapping


def protection_of(
    *, pid: int, name: str, user: str, kernel: bool, platform_user: str, names: frozenset[str],
    ancestors: Collection[str],
) -> str | None:
    """Why the process is protected, the first rule that holds: "pid_1", "kernel", "sshd" ("sshd" or "sshd-..."),
    "platform" (run by `platform_user`, or under one of its processes: `ancestors` are the accounts of the process's
    ancestors) or "group" (its name is one of the group's `names`); else None."""
    ...
    if user == platform_user or platform_user in ancestors:
        return "platform"
    ...


def ancestor_accounts(parents: Mapping[int, tuple[int, str]]) -> dict[int, frozenset[str]]:
    """For each PID of `parents` (PID to its parent's PID and its account), the accounts of its ancestors found there.
    A parent missing from the map ends a chain, and so does a PID seen twice in one. One pass: each PID is walked
    once, without recursion."""
    known: dict[int, frozenset[str]] = {}
    for first in parents:
        chain: list[int] = []
        seen: set[int] = set()
        pid = first
        while pid in parents and pid not in known and pid not in seen:
            seen.add(pid)
            chain.append(pid)
            pid = parents[pid][0]
        for member in reversed(chain):
            ppid = parents[member][0]
            if ppid not in parents:
                known[member] = frozenset()
            else:
                known[member] = frozenset({parents[ppid][1]}) | known.get(ppid, frozenset())
    return known
```

In a loop, the last member's parent is not yet in `known`, so it gets only that parent's account. Every other member's parent is resolved first.

## Appendix E: the stack test

```python
def test_the_owner_ends_a_runaway_process_through_caddy(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "process-actions-stack"}).json()["id"]
    server = {"name": "fake-server-actions", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200

    # A runaway process: a busy loop of its own session, as root.
    loop = "setsid sh -c 'while :; do :; done' > /dev/null 2>&1 < /dev/null & echo $!"
    started = _compose_with_fake_server("exec", "-T", "fake-server", "sh", "-c", loop)
    assert started.returncode == 0, started.stderr
    pid = int(started.stdout.strip())
    try:
        origin = Origin(_env("STACK_URL"))
        cookie = {"Cookie": f"megoo_session={owner.cookies.get('megoo_session')}"}
        with connect(_processes_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as socket:
            socket.send(json.dumps({"type": "watch", "server_id": server_id}))
            watching = json.loads(socket.recv(timeout=30))
            assert watching["type"] == "watching", watching
            # The start time as the browser has it, from the row.
            row = next(row for row in watching["processes"] if row["pid"] == pid)
            first = next(row for row in watching["processes"] if row["pid"] == 1)

            refused = owner.post(f"/api/servers/{server_id}/processes/1/signal",
                                 json={"start": first["start"], "signal": "TERM", "reason": "Not PID 1"}, timeout=30)
            assert (refused.status_code, refused.json()) == (409, {"detail": "protected"})

            ended = owner.post(f"/api/servers/{server_id}/processes/{pid}/signal",
                               json={"start": row["start"], "signal": "TERM", "reason": "Runaway loop"}, timeout=30)
            assert ended.status_code == 200, ended.text
            assert (ended.json()["name"], ended.json()["pid"]) == ("sh", pid)

            deadline = time.monotonic() + 15
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    pytest.fail(f"PID {pid} not gone from the table within 15 s")
                message = json.loads(socket.recv(timeout=left))
                if message["type"] == "changes" and {"pid": pid, "start": row["start"]} in message["gone"]:
                    break

        stat = _compose_with_fake_server("exec", "-T", "fake-server", "ps", "-o", "stat=", "-p", str(pid))
        assert stat.stdout.strip() in ("",) or stat.stdout.strip().startswith("Z"), stat.stdout
        audit = _audit_of_server(server_id)
        assert ("processes.signal_sent", "success") in audit, audit
        assert ("processes.signal_sent", "failure") in audit, audit
    finally:
        _compose_with_fake_server("exec", "-T", "fake-server", "kill", "-KILL", str(pid))
```

## Appendix F: `docs/server-setup.md`, "Before an action"

> Before an action on a process (End, Kill, HUP, STOP, CONT or Change priority), the backend reads the process as the server's account. It runs `sh -s <pid>` with a read-only script on stdin. The script prints `/proc/<pid>/stat` and the process's account, then the account of each ancestor: its parent, that parent's parent, and so on. It reads at most 64 of them and stops at PID 1. It needs no privilege, writes nothing and never reads a command line or an environment. The action is refused when the process is gone, when its start time differs from the one the person's table showed, or when it is protected. A process is protected when it is PID 1, a kernel thread or `sshd`, or when it or any of its ancestors runs as the server's account. That last rule covers what a platform session runs through `sudo megoo-ctl`, such as a live container log. The group's protected names are protected too. Only then does the backend call `megoo-ctl signal` or `priority`, which checks the start time again as root.

## Final verification

From `backend/`:
- `make test-security` (from the repository root): every security suite, the new PID-reuse and platform-session tests among them.
- `megoocolab-runner services run stack -- uv run pytest -m stack`
- `megoocolab-runner services run test -- uv run pytest`: the full backend suite. It runs serially, since the backend has no `pytest-xdist` and no parallel form. Compare against the baseline and rerun known flaky tests alone.

From `frontend/`: `npx tsc --noEmit`, `npx eslint src/lib/processes`, and `npm test` (vitest runs in parallel by itself).
