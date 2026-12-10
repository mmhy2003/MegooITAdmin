"""megoo-setup.sh, run as root in the fake server on scratch accounts: what it changes, what it checks, and what it
refuses before changing anything."""

from uuid import uuid4

import pytest

from app.ssh import hostkeys

FROM = "192.0.2.10,10.0.0.0/8"
CTL = "/usr/local/sbin/megoo-ctl"


@pytest.fixture(scope="module")
def key(platform_ssh_key) -> str:
    return platform_ssh_key.public_line


@pytest.fixture
def scratch(fake_server):
    """A fresh account name, removed afterwards with its sudo rule."""
    name = f"megoo-t{uuid4().hex[:8]}"
    yield name
    fake_server.exec("userdel", "-r", name)
    fake_server.exec("rm", "-f", f"/etc/sudoers.d/megoo-ctl-{name}")


def files(name: str) -> list[str]:
    return [CTL, f"/etc/sudoers.d/megoo-ctl-{name}", f"/home/{name}/.ssh/authorized_keys", f"/home/{name}/.ssh"]


def prepare(fake_server, name: str, key: str):
    return fake_server.setup("--user", name, "--from", FROM, "--key", key)


def owner_and_mode(fake_server, path: str) -> str:
    return fake_server.exec("stat", "-c", "%U %a", path).stdout.strip()


def test_a_first_run_prepares_everything_and_check_passes(fake_server, scratch, key):
    result = prepare(fake_server, scratch, key)

    assert result.returncode == 0, result.stdout + result.stderr
    for line in (
        f"Created the account {scratch}.",
        f"Added {scratch} to systemd-journal.",
        f"Added {scratch} to adm.",
        f"Wrote /etc/sudoers.d/megoo-ctl-{scratch}.",
        f"Wrote /home/{scratch}/.ssh/authorized_keys.",
        "The server is ready.",
    ):
        assert line in result.stdout
    keyfile = fake_server.exec("cat", f"/home/{scratch}/.ssh/authorized_keys").stdout
    assert keyfile == f'from="{FROM}" {key}\n'
    assert owner_and_mode(fake_server, CTL) == "root 755"
    assert owner_and_mode(fake_server, f"/etc/sudoers.d/megoo-ctl-{scratch}") == "root 440"
    assert owner_and_mode(fake_server, f"/home/{scratch}/.ssh/authorized_keys") == f"{scratch} 600"
    assert owner_and_mode(fake_server, f"/home/{scratch}/.ssh") == f"{scratch} 700"

    check = fake_server.setup("--check", "--user", scratch)

    assert check.returncode == 0, check.stdout + check.stderr
    assert "[FAIL]" not in check.stdout
    assert hostkeys.fingerprint(key) in check.stdout
    assert FROM in check.stdout


def test_a_second_run_changes_no_file(fake_server, scratch, key):
    def stats() -> str:
        return fake_server.exec("stat", "-c", "%n %i %Y %a %U", *files(scratch)).stdout

    assert prepare(fake_server, scratch, key).returncode == 0
    before = stats()

    again = prepare(fake_server, scratch, key)

    assert again.returncode == 0, again.stdout + again.stderr
    assert "Nothing to change." in again.stdout
    assert stats() == before


def test_a_missing_group_fails_check_and_a_new_run_repairs_it(fake_server, scratch, key):
    assert prepare(fake_server, scratch, key).returncode == 0
    fake_server.exec("gpasswd", "-d", scratch, "adm")

    check = fake_server.setup("--check", "--user", scratch)

    assert check.returncode == 1
    assert f"[FAIL] {scratch} is not in adm." in check.stdout
    assert "1 check(s) failed." in check.stdout

    repaired = prepare(fake_server, scratch, key)

    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    assert f"Added {scratch} to adm." in repaired.stdout


def test_it_leaves_docker(fake_server, scratch, key):
    assert fake_server.exec("useradd", "-m", "-G", "docker", scratch).returncode == 0

    result = prepare(fake_server, scratch, key)

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Removed {scratch} from the docker group" in result.stdout
    assert "docker" not in fake_server.exec("id", "-Gn", scratch).stdout.split()


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--key", "not a key"),
        ("--key", 'ssh-ed25519 AAAA" x'),
        ("--from", '1.2.3.4" command="id'),
        ("--from", "1.2.3.4 5.6.7.8"),
        ("--from", "<platform-address>"),
        ("--from", None),
        ("--user", "root"),
        ("--user", "Bad;name"),
    ],
)
def test_bad_input_stops_before_any_change(fake_server, scratch, key, option, value):
    given = {"--user": scratch, "--from": FROM, "--key": key, option: value}
    args = [part for name, given_value in given.items() if given_value is not None for part in (name, given_value)]

    result = fake_server.setup(*args)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "Nothing was changed." in result.stderr
    assert fake_server.exec("getent", "passwd", scratch).returncode != 0
    assert fake_server.exec("test", "-e", "/etc/sudoers.d/megoo-ctl-root").returncode != 0


def test_a_uid_0_account_is_refused(fake_server, key):
    result = fake_server.setup("--user", "megoo-root", "--from", FROM, "--key", key)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "Nothing was changed." in result.stderr


def test_an_invalid_sudoers_file_is_not_installed(fake_server, scratch, key):
    stub = fake_server.exec(
        "sh", "-c", "printf '#!/bin/sh\\nexit 1\\n' > /usr/local/sbin/visudo && chmod 0755 /usr/local/sbin/visudo"
    )
    assert stub.returncode == 0, stub.stderr
    try:
        result = prepare(fake_server, scratch, key)
    finally:
        fake_server.exec("rm", "-f", "/usr/local/sbin/visudo")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "was not installed" in result.stderr
    assert fake_server.exec("test", "-e", f"/etc/sudoers.d/megoo-ctl-{scratch}").returncode != 0
    leftovers = fake_server.exec("sh", "-c", "ls -A /etc/sudoers.d | grep '^\\.megoo-ctl\\.' || true")
    assert leftovers.stdout == ""


def test_check_of_a_missing_account_fails(fake_server, scratch):
    result = fake_server.setup("--check", "--user", scratch)

    assert result.returncode == 1
    assert f"[FAIL] The account {scratch} does not exist." in result.stdout


@pytest.fixture
def victim(fake_server):
    """A root-owned directory holding a root-owned file, which the account must never get through a symlink."""
    path = f"/var/tmp/victim-{uuid4().hex[:8]}"
    made = fake_server.exec("sh", "-c", f"install -d -m 0755 {path} && install -m 0644 /dev/null {path}/file")
    assert made.returncode == 0, made.stderr
    yield path
    fake_server.exec("rm", "-rf", path)


@pytest.mark.parametrize(
    ("link", "target"),
    [(".ssh", ""), (".ssh/authorized_keys", "/file")],
)
def test_a_symlink_in_the_accounts_ssh_directory_is_refused(fake_server, scratch, key, victim, link, target):
    assert prepare(fake_server, scratch, key).returncode == 0
    home = f"/home/{scratch}"
    swapped = fake_server.exec("sh", "-c", f"rm -rf {home}/{link} && ln -s {victim}{target} {home}/{link}", user=scratch)
    assert swapped.returncode == 0, swapped.stderr

    result = prepare(fake_server, scratch, key)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "is a symbolic link" in result.stderr
    assert "Nothing was changed." in result.stderr
    assert owner_and_mode(fake_server, victim) == "root 755"
    assert owner_and_mode(fake_server, f"{victim}/file") == "root 644"
    assert fake_server.exec("cat", f"{victim}/file").stdout == ""


@pytest.fixture(scope="module")
def commands_key(commands_ssh_key) -> str:
    return commands_ssh_key.public_line


@pytest.fixture
def runner(fake_server):
    """A fresh name for a command account, removed afterwards with its sudo rule."""
    name = f"megoo-r{uuid4().hex[:8]}"
    yield name
    fake_server.exec("userdel", "-r", name)
    fake_server.exec("rm", "-f", f"/etc/sudoers.d/megoo-run-{name}")


def prepare_with_commands(fake_server, name: str, key: str, runner: str, commands_key: str):
    return fake_server.setup(
        "--user", name, "--from", FROM, "--key", key, "--commands-key", commands_key, "--commands-user", runner
    )


def accounts(fake_server) -> str:
    return fake_server.exec("getent", "passwd").stdout


def test_commands_key_creates_the_command_account_and_check_passes(fake_server, scratch, key, runner, commands_key):
    result = prepare_with_commands(fake_server, scratch, key, runner, commands_key)

    assert result.returncode == 0, result.stdout + result.stderr
    for line in (
        f"Created the account {runner}.",
        f"Added {runner} to systemd-journal.",
        f"Added {runner} to adm.",
        f"Wrote /etc/sudoers.d/megoo-run-{runner}.",
        f"Wrote /home/{runner}/.ssh/authorized_keys.",
        f"sudo allows {scratch} only {CTL}.",
        f"sudo allows {runner} everything.",
        "The server is ready.",
    ):
        assert line in result.stdout
    assert "[FAIL]" not in result.stdout
    assert fake_server.exec("id", "-u", runner).stdout.strip() != "0"
    groups = fake_server.exec("id", "-Gn", runner).stdout.split()
    assert {"systemd-journal", "adm"} <= set(groups)
    assert "docker" not in groups
    keyfile = fake_server.exec("cat", f"/home/{runner}/.ssh/authorized_keys").stdout
    assert keyfile == f'from="{FROM}" {commands_key}\n'
    assert owner_and_mode(fake_server, f"/home/{runner}/.ssh/authorized_keys") == f"{runner} 600"
    assert owner_and_mode(fake_server, f"/etc/sudoers.d/megoo-run-{runner}") == "root 440"
    assert "(ALL) NOPASSWD: ALL" in fake_server.exec("sudo", "-l", "-U", runner).stdout
    assert fake_server.exec("sudo", "-n", "true", user=runner).returncode == 0
    login = fake_server.exec("sudo", "-l", "-U", scratch).stdout
    assert f"NOPASSWD: {CTL}" in login
    assert "NOPASSWD: ALL" not in login
    leftovers = fake_server.exec("sh", "-c", "ls -A /etc/sudoers.d | grep '^\\.megoo-run\\.' || true")
    assert leftovers.stdout == ""

    check = fake_server.setup("--check", "--user", scratch, "--commands-user", runner)

    assert check.returncode == 0, check.stdout + check.stderr
    assert "[FAIL]" not in check.stdout
    assert hostkeys.fingerprint(commands_key) in check.stdout
    assert f"[ok]   {runner} does not accept the platform's key." in check.stdout


def test_a_second_run_with_the_commands_key_changes_nothing(fake_server, scratch, key, runner, commands_key):
    assert prepare_with_commands(fake_server, scratch, key, runner, commands_key).returncode == 0

    again = prepare_with_commands(fake_server, scratch, key, runner, commands_key)

    assert again.returncode == 0, again.stdout + again.stderr
    assert "Nothing to change." in again.stdout


def test_the_command_account_leaves_docker(fake_server, scratch, key, runner, commands_key):
    assert fake_server.exec("useradd", "-m", "-G", "docker", runner).returncode == 0

    result = prepare_with_commands(fake_server, scratch, key, runner, commands_key)

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Removed {runner} from the docker group" in result.stdout
    assert "docker" not in fake_server.exec("id", "-Gn", runner).stdout.split()


def test_without_the_commands_key_no_command_account_is_made(fake_server, scratch, key):
    before = accounts(fake_server)
    rules = fake_server.exec("ls", "/etc/sudoers.d").stdout

    result = prepare(fake_server, scratch, key)

    assert result.returncode == 0, result.stdout + result.stderr
    added = set(accounts(fake_server).splitlines()) - set(before.splitlines())
    assert [line.split(":")[0] for line in added] == [scratch]
    new_rules = set(fake_server.exec("ls", "/etc/sudoers.d").stdout.split()) - set(rules.split())
    assert new_rules == {f"megoo-ctl-{scratch}"}

    check = fake_server.setup("--check", "--user", scratch)

    assert check.returncode == 0, check.stdout + check.stderr
    assert "[FAIL]" not in check.stdout


def test_check_of_a_named_command_account_that_is_missing_fails(fake_server, scratch, key, runner):
    assert prepare(fake_server, scratch, key).returncode == 0

    check = fake_server.setup("--check", "--user", scratch, "--commands-user", runner)

    assert check.returncode == 1
    assert f"[FAIL] The command account {runner} does not exist." in check.stdout


@pytest.mark.parametrize(
    "case",
    [
        "no --from",
        "check",
        "not a key",
        "quote",
        "root",
        "the login account",
        "uid 0",
        "bad name",
        "the platform key",
        "the platform key renamed",
    ],
)
def test_bad_command_account_input_stops_before_any_change(fake_server, scratch, key, runner, commands_key, case):
    given = {
        "--user": scratch,
        "--from": FROM,
        "--key": key,
        "--commands-key": commands_key,
        "--commands-user": runner,
    }
    if case == "no --from":
        del given["--from"]
    elif case == "not a key":
        given["--commands-key"] = "not a key"
    elif case == "quote":
        given["--commands-key"] = 'ssh-ed25519 AAAA" x'
    elif case == "root":
        given["--commands-user"] = "root"
    elif case == "the login account":
        given["--commands-user"] = scratch
    elif case == "uid 0":
        given["--commands-user"] = "megoo-root"
    elif case == "bad name":
        given["--commands-user"] = "Bad;name"
    elif case == "the platform key":
        given["--commands-key"] = key
    elif case == "the platform key renamed":
        given["--commands-key"] = " ".join(key.split()[:2] + ["another-comment"])
    args = [part for pair in given.items() for part in pair]
    if case == "check":
        args = ["--check", "--user", "megoo", "--commands-key", commands_key]

    result = fake_server.setup(*args)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "Nothing was changed." in result.stderr
    assert fake_server.exec("getent", "passwd", scratch).returncode != 0
    assert fake_server.exec("getent", "passwd", runner).returncode != 0
    for name in (runner, scratch, "root", "megoo-root"):
        assert fake_server.exec("test", "-e", f"/etc/sudoers.d/megoo-run-{name}").returncode != 0, name


def test_check_fails_when_the_command_accounts_key_file_holds_two_keys(fake_server, scratch, key, runner, commands_key):
    assert prepare_with_commands(fake_server, scratch, key, runner, commands_key).returncode == 0
    fake_server.append(f"/home/{runner}/.ssh/authorized_keys", f"{key}\n")

    check = fake_server.setup("--check", "--user", scratch, "--commands-user", runner)

    assert check.returncode == 1, check.stdout + check.stderr
    assert f"[FAIL] /home/{runner}/.ssh/authorized_keys must hold exactly one key" in check.stdout
    # The second key is the platform's.
    assert f"[FAIL] {runner} accepts the platform's key" in check.stdout
    assert "2 check(s) failed." in check.stdout


def test_check_fails_when_the_command_account_accepts_the_platform_key(fake_server, scratch, key, runner, commands_key):
    """The command account is root: the key the backend, the collector and the logs worker hold may not open it."""
    assert prepare_with_commands(fake_server, scratch, key, runner, commands_key).returncode == 0
    written = fake_server.exec(
        "sh", "-c", f"printf '%s\\n' 'from=\"{FROM}\" {key}' > /home/{runner}/.ssh/authorized_keys"
    )
    assert written.returncode == 0, written.stderr

    check = fake_server.setup("--check", "--user", scratch, "--commands-user", runner)

    assert check.returncode == 1, check.stdout + check.stderr
    assert f"[FAIL] {runner} accepts the platform's key, the key {scratch} signs in with." in check.stdout
    assert "1 check(s) failed." in check.stdout


def test_a_symlink_in_the_command_accounts_ssh_directory_is_refused(
    fake_server, scratch, key, runner, commands_key, victim
):
    assert prepare_with_commands(fake_server, scratch, key, runner, commands_key).returncode == 0
    swapped = fake_server.exec("sh", "-c", f"rm -rf /home/{runner}/.ssh && ln -s {victim} /home/{runner}/.ssh")
    assert swapped.returncode == 0, swapped.stderr

    result = prepare_with_commands(fake_server, scratch, key, runner, commands_key)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "is a symbolic link" in result.stderr
    assert owner_and_mode(fake_server, victim) == "root 755"
