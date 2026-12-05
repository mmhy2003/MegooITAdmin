# MITA-38 design: close the protection gap and prove process actions end to end

## Goal

MITA-37 already shipped every scope line of this task. This task closes the three points that were thinner than the task text:

1. Nobody can kill what a platform session runs as root (today: the `docker logs --follow` behind a live container log).
2. The PID-reuse test of `make test-security` really replaces a process under the same PID.
3. A stack test proves, through Caddy and the built images, that an admin ends a runaway process.

No screen changes, apart from one text.

## Terms

- **Action**: End (TERM), Kill (KILL), HUP, STOP, CONT or Change priority, on one process.
- **Process identity**: a PID together with its start time (clock ticks since boot). Avoid "PID" alone for a process.
- **Protected process**: a process no action may touch. Avoid "locked process", "system process".
- **Platform account**: the account the platform signs in as on a server (`megoo` by default). Avoid "service account".
- **Platform session**: an SSH session the platform itself holds on a server as the platform account, with everything started inside it. A terminal a person opens through the platform signs in as another account and is not a platform session. Avoid "megoo session", "worker connection".
- **Ancestors**: a process's parent, that parent's parent, and so on.
- **Real replacement**: process A ends, process B starts and gets A's PID. Avoid "simulated reuse" for this.
- **megoo-ctl**: the root-owned script on each server, the only thing the platform account may run with sudo.

## Decisions

No decision here is locked: each can be changed later without migrating data or servers.

- MITA-38 delivers the tests and the protection gap, not only a record that MITA-37 covered it (your answer).
- The PID-reuse test becomes a real replacement. The fake server of the backend tests gets the `SYS_ADMIN` capability, and a small helper starts B with A's PID. It replaces today's test (your answer).
- The new protection rule is "follow the parents": a process is protected when it, or any of its ancestors, runs as the platform account (your answer). Rejected: Linux's login id (`/proc/<pid>/loginuid`), which is unset in containers and on servers without audit, so it would protect nothing there and the fake server could not test it. Rejected: also locking people's terminals, which needs the backend to track each terminal's process and stops an admin from ending a colleague's hung program.
- The rule keeps the value `platform`. The socket's row format, the audit detail and the frontend's types do not change.
- The lock's text changes from "A process of MegooITAdmin's own account." to "Runs as MegooITAdmin's own account, or inside one of its sessions."
- megoo-ctl stays at version 2. No server has to run its setup script again.
- The action route reads at most 64 ancestors. A longer chain is read that far and no further.
- An ancestor that cannot be read ends the chain there. The process is then judged on what was read.
- The capability goes only into `tools/fake-server/docker-compose.test.yml`. The fake server of the stack and of `make up STACK=dev|e2e` stays without it.
- The "wrong start time" case stays covered where it already is: `test_process_actions_api.py` sends a start time one tick off and expects `pid_reused`.
- "Production groups require a reason" stays as MITA-37 decided it: the group's "Require a reason" switch, for End, Kill and STOP.

## Verified facts

- Both action routes need Manage processes (`backend/app/processes/actions_router.py`, line 20; `backend/tests/security/test_permission_coverage.py`, line 142).
- An action checks, in order: the reason rule, megoo-ctl's version, the target read as the platform account, the start time, the protection, and only then `sudo megoo-ctl signal|priority` (`backend/app/processes/actions.py`, lines 89 to 119). megoo-ctl compares the start time again as root (`backend/app/ssh/megoo-setup.sh`, line 120) and refuses PID 1 (line 111).
- One function decides protection for the table's lock and for the refusal (`backend/app/processes/protection.py`; called from `worker/feed.py` line 153 and `actions.py` line 101). Its platform rule is `user == platform_user` (line 19).
- The feed's rows carry each process's parent (`backend/app/processes/feed.sh`, the `P` line; `parse.py`, line 193). The action route reads only the one target: its `/proc/<pid>/stat` line and its account (`backend/app/processes/target.sh`).
- The only long-running root command of a platform session is `sudo -n megoo-ctl docker logs <id> --follow` (`backend/app/logs/sources.py`, line 110). The other sudo calls are short: `docker ps`, `ports`, `files`, `signal`, `priority`.
- Terminals sign in as an account the person picks, not as the platform account (`docs/server-setup.md`, line 83).
- Today's PID-reuse test keeps process A alive and sends A's PID with B's start time (`backend/tests/security/test_process_actions.py`, line 32).
- Docker's default seccomp profile makes `clone3` answer "not available" (Docker Engine 23.0 release notes, through Context7). Whether a container with `SYS_ADMIN` may call it was not run here: this session is read-only.
- The fake server is `debian:trixie-slim` with sshd as PID 1 (`tools/fake-server/Dockerfile`, `entrypoint.sh`). Its fake `docker` follows a file when called with `--follow` (`tools/fake-server/fake-tool`, line 14).
- The stack test for processes covers only the live table (`backend/tests/test_stack.py`, line 969). `_audit_of_server` reads a server's audit events there (line 567).
- `make test-security` runs `backend/tests/security` (`Makefile`), and CI runs it (`.github/workflows/ci.yml`, line 62). `AGENTS.md` (line 60) lists the suites and does not name the process-actions suite.
- `docs/server-setup.md` describes the process feed and the details calls (line 274) but not what an action reads.

## Architecture

**The rule (`backend/app/processes/protection.py`)**

`protection_of` gains one input: the accounts that run the process's ancestors. The platform rule becomes "the process's account, or one of those accounts, is the platform account". The order stays: PID 1, kernel thread, sshd, platform, group name.

**The table's lock (`backend/app/processes/worker/feed.py`)**

For each sample the worker builds a map from PID to parent and account, and follows each process's parents in it. Results are remembered per sample, so the whole table costs one pass. A PID seen twice in a chain stops the walk. Nothing new is read from the server.

**The refusal (`backend/app/processes/target.sh`, `parse.py`, `actions.py`)**

`target.sh` keeps its two lines (the stat line, the account) and then prints the account of each ancestor, at most 64, stopping at PID 1 or 0. It still needs no privilege and writes nothing. `parse_target` returns them in `Target.ancestors`. `actions.py` passes them to `protection_of`. The order of the checks does not change.

**The helper for a real replacement (`tools/fake-server/`)**

A script `start-with-pid <pid> <command…>` in the fake server image starts the command with exactly that PID, through `clone3` with `set_tid`. It is written in Perl, which the Debian base image carries, so the image gains no package. If Perl cannot make the call, the fallback is a small C program built in a stage of the Dockerfile. `docker-compose.test.yml` gains `cap_add: [SYS_ADMIN]` with a comment saying why.

**Frontend (`frontend/src/lib/processes/format.ts`)**

Only the text of `PROTECTION_TEXT.platform`.

**Documentation**

- `docs/server-setup.md`: a short part on what an action reads before it acts (the target and its ancestors, as the platform account), next to the process feed's table.
- `README.md` (near line 306): one sentence listing the built-in protected processes, with the platform sessions.
- `AGENTS.md` (line 60): the process-actions suite joins the list of security suites.

## Data and interfaces

- `protection_of(*, pid, name, user, kernel, platform_user, names, ancestors)`: `ancestors` is the accounts of the process's ancestors.
- `target.sh` output: line 1 the stat line, line 2 the account, then one account per line for each ancestor, nearest first.
- `parse.Target` gains `ancestors: tuple[str, ...]`.
- No change to the routes, the socket messages, the audit events, the database or megoo-ctl.

## Error handling and edge cases

- **A root process inside a platform session**: the row shows the lock with the new text, and an action answers 409 `protected` with `protection: platform` in the failure event. megoo-ctl is not called.
- **An ancestor ends during the read**: the chain ends there. If the platform session itself is ending, its root children are ending with it.
- **The table is cut at 5,000 processes**: a parent can be missing from the sample, so a row may show no lock. The action route reads the chain itself and still refuses.
- **`/proc` hides other accounts**: the platform account cannot read such a target at all, and the action answers `process_gone`, as today.
- **A person's terminal signed in as the platform account** (the setup guide allows it): its processes were already protected; what it runs through `sudo megoo-ctl` now is too.
- **A root process outside any platform session**: not protected, as today. The existing action tests act on such processes and must keep passing.

## Testing

- **The rule, pure** (`tests/processes/test_process_protection.py`): an ancestor of the platform account gives `platform`; no such ancestor gives none; the rule order holds.
- **The target read** (`tests/processes/test_process_parse.py` and against the fake server): `target.sh` prints the ancestors of a real process started as the platform account through `sudo megoo-ctl docker logs web --follow`; `parse_target` reads them; a chain ends at PID 1.
- **The table** (`tests/processes/test_process_running_feed.py`): the root processes behind that `docker logs` carry `protected: platform`; a root process started outside does not.
- **Security suite** (`tests/security/test_process_actions.py`):
  - *PID reuse, PRD 16.1, a real replacement.* Start A and note its identity. End A and wait until its PID is free. Start B with A's PID through the helper. Send Kill with A's identity. Expect 409 `pid_reused`, B alive, no megoo-ctl call, and a failure event that holds B's name and A's start time.
  - *The platform session.* Signal and priority on a root process behind `sudo megoo-ctl docker logs --follow` both answer `protected` with `platform`, before megoo-ctl is called, and the process is alive.
- **megoo-ctl as root** (`tests/security/test_server_setup.py`): after a real replacement, `megoo-ctl signal KILL <pid> <A's start>` exits 3 and B is alive.
- **Stack** (`tests/test_stack.py`): `test_the_owner_ends_a_runaway_process_through_caddy`. Register and pin the fake server. Start a busy loop on it. Watch `/api/ws/processes` and take the row's start time, as the browser would. Post End with a reason through Caddy. Expect 200, the process gone on the server, its PID in a `changes` message's `gone`, and `processes.signal_sent` with `success` in the server's audit events. In the same test, End on PID 1 answers 409 `protected`.
- **Frontend**: the text test of `format.ts`.
- **Order of work**: the plan's first step proves the helper on this host (B gets A's PID in the test fake server). If it cannot, I come back to you before the rest is built.
- **Runs**: focused suites per step; `make test-security`, the stack suite and the full backend suite on the last step.

## Risks

- **The test host or CI refuses `clone3` even with `SYS_ADMIN`** (seccomp, AppArmor, an old kernel). The first step would show it here; a failing security job would show it in CI.
- **A was not fully collected when B starts.** The PID is then still taken and the helper fails. The test would fail with that error, not pass wrongly.
- **The capability changes what root can do in the test fake server.** A test that relied on a refused operation would fail in the full backend run. The platform account is not root, so its rights do not change.
- **The rule protects too much.** A root process outside a platform session would refuse actions, and the existing action tests would fail.
- **The table and the route disagree for a moment.** The dialog then shows "This process is protected. Nothing was sent."
- **The stack test is slow or timing-dependent.** It waits for the feed's next sample (2 seconds) and for the process to end. A flaky run in CI would show it.

## Deferred

- **megoo-ctl refusing protected processes itself, as root.** It would need version 3 and the setup script run again on every server. Reopened when megoo-ctl is next raised for another reason, such as service or container actions.
- **Closing the gap between megoo-ctl's start-time check and its signal** (a few microseconds, noted in MITA-37). It needs a helper that is not a shell script. Reopened with the same version raise.
- **Protecting people's terminals.** Reopened by a request for it.
- **A "production" flag on groups.** Reopened when another feature needs to tell production groups apart.

## Out of scope

- New actions, signalling several processes at once, and any change to the confirmation dialog.
- Services and Containers tabs and their actions.
- Changes to megoo-ctl, to the sudo rule, or to the setup script.
- Windows servers.
