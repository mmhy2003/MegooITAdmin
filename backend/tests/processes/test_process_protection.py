from app.processes.protection import ancestor_accounts, protection_of


def protection(*, pid=100, name="worker", user="www-data", kernel=False, names=frozenset(), ancestors=()):
    return protection_of(
        pid=pid, name=name, user=user, kernel=kernel, platform_user="megoo", names=names, ancestors=ancestors
    )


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


def test_a_process_under_the_platform_account_is_protected():
    assert protection(user="root", ancestors=("root", "megoo")) == "platform"


def test_ancestors_of_other_accounts_protect_nothing():
    assert protection(user="root", ancestors=("root", "www-data")) is None


def test_the_rule_order_holds_with_ancestors():
    megoo = ("root", "megoo")
    assert protection(pid=1, user="root", ancestors=megoo) == "pid_1"
    assert protection(name="sshd-session", user="root", ancestors=megoo) == "sshd"
    assert protection(name="postgres", names=frozenset({"postgres"}), ancestors=megoo) == "platform"


def test_a_group_name_matches_exactly():
    assert protection(name="postgres", names=frozenset({"postgres"})) == "group"
    assert protection(name="postgresql", names=frozenset({"postgres"})) is None


def test_any_other_process_is_not_protected():
    assert protection() is None


def test_ancestor_accounts_follow_each_chain_to_its_top():
    parents = {1: (0, "root"), 10: (1, "megoo"), 20: (10, "root"), 30: (20, "root")}

    assert ancestor_accounts(parents) == {
        1: frozenset(),
        10: frozenset({"root"}),
        20: frozenset({"root", "megoo"}),
        30: frozenset({"root", "megoo"}),
    }


def test_a_parent_missing_from_the_map_ends_the_chain():
    parents = {20: (10, "root"), 30: (20, "www-data")}

    assert ancestor_accounts(parents) == {20: frozenset(), 30: frozenset({"root"})}


def test_a_loop_of_parents_ends():
    accounts = ancestor_accounts({5: (6, "alice"), 6: (5, "bob")})

    assert "bob" in accounts[5] and "alice" in accounts[6]


def test_a_3000_deep_chain_is_walked_without_recursion():
    parents = {pid: (pid - 1, "megoo" if pid == 1 else "root") for pid in range(1, 3001)}

    accounts = ancestor_accounts(parents)

    assert accounts[1] == frozenset()
    assert accounts[3000] == frozenset({"root", "megoo"})
