from app.processes.protection import protection_of


def protection(*, pid=100, name="worker", user="www-data", kernel=False, names=frozenset()):
    return protection_of(pid=pid, name=name, user=user, kernel=kernel, platform_user="megoo", names=names)


def test_pid_1_wins_over_a_group_name():
    assert protection(pid=1, name="systemd", user="root", names=frozenset({"systemd"})) == "pid_1"


def test_a_kernel_thread_is_protected():
    assert protection(pid=2, name="kthreadd", user="root", kernel=True) == "kernel"


def test_sshd_and_its_sessions_are_protected_but_not_a_lookalike():
    assert protection(name="sshd") == "sshd"
    assert protection(name="sshd-session") == "sshd"
    assert protection(name="sshdx") is None


def test_the_platform_user_is_protected():
    assert protection(user="megoo") == "platform"


def test_a_group_name_matches_exactly():
    assert protection(name="postgres", names=frozenset({"postgres"})) == "group"
    assert protection(name="postgresql", names=frozenset({"postgres"})) is None


def test_any_other_process_is_not_protected():
    assert protection() is None
