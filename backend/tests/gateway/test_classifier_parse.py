"""The classifier's parser: parts, wrappers, redirects and what it cannot read through."""

import pytest

from app.gateway.classifier.parse import OPAQUE_REASONS, Part, parse


def programs(command: str) -> list[str]:
    return [part.program for part in parse(command).parts]


@pytest.mark.parametrize("separator", [";", "&&", "||", "|", "&", "\n"])
def test_each_separator_splits_parts(separator):
    parsed = parse(f"uptime {separator} df -h")

    assert [part.argv for part in parsed.parts] == [("uptime",), ("df", "-h")]
    assert parsed.opaque == ()


def test_a_quoted_separator_stays_inside_one_argument():
    parsed = parse("echo 'a;b' \"c && d\" ';' x\\;y")

    assert [part.argv for part in parsed.parts] == [("echo", "a;b", "c && d", ";", "x;y")]


def test_a_quoted_line_break_does_not_split():
    parsed = parse("echo 'a\nb'")

    assert [part.argv for part in parsed.parts] == [("echo", "a\nb")]


def test_a_comment_sign_hides_nothing():
    assert programs("echo a#b; reboot") == ["echo", "reboot"]


@pytest.mark.parametrize(
    ("command", "argv"),
    [
        ("sudo -u postgres psql", ("psql",)),
        ("nice -n 10 du", ("du",)),
        ("timeout 5 df", ("df",)),
        ("nohup x", ("x",)),
        ("env A=1 B=2 ls", ("ls",)),
        ("FOO=1 ls", ("ls",)),
        ("stdbuf -oL tail f", ("tail", "f")),
        ("sudo nice -n 5 timeout -s KILL 10 ls -l", ("ls", "-l")),
    ],
)
def test_wrappers_are_looked_through(command, argv):
    (part,) = parse(command).parts

    assert part.argv == argv
    assert part.program == argv[0]
    assert part.raw == command


@pytest.mark.parametrize(
    "wrapper",
    [
        "sudo --user root",
        "sudo --user=root",
        "sudo --group adm --host h --prompt p --chdir /tmp",
        "sudo --role r --type t --other-user u --close-from 3",
        "sudo -U u -T 10 -r r -t t -D /tmp -R /",
        "timeout --signal KILL 5",
        "timeout --kill-after 3 --signal=KILL 5",
        "nice --adjustment 5",
        "ionice --class 2 --classdata 7",
        "env --unset A --chdir /tmp -C /tmp",
        "stdbuf --input 0 --output L --error 0",
    ],
)
def test_long_wrapper_options_take_their_values(wrapper):
    (part,) = parse(f"{wrapper} rm -rf /etc").parts

    assert part.argv == ("rm", "-rf", "/etc")


@pytest.mark.parametrize(
    "command", ["env -S 'rm -rf /etc'", "env -S'rm -rf /etc'", "env --split-string='rm -rf /etc'"]
)
def test_env_split_string_is_parsed_as_nested_code(command):
    parsed = parse(command)

    assert parsed.opaque == ("shell_code",)
    assert parsed.parts[-1] == Part(
        argv=("rm", "-rf", "/etc"), program="rm", raw="rm -rf /etc", redirects=(), nested=True
    )


def test_env_alone_keeps_the_program_env():
    (part,) = parse("env").parts
    (with_options,) = parse("env -i A=1").parts

    assert part.program == "env"
    assert with_options.argv == ("env", "-i", "A=1")


def test_shell_keywords_are_looked_through():
    assert programs("if true; then reboot; fi") == ["true", "reboot", ""]


@pytest.mark.parametrize(
    ("command", "argv", "redirects"),
    [
        ("echo x > /tmp/f", ("echo", "x"), ("/tmp/f",)),
        ("echo x >> f", ("echo", "x"), ("f",)),
        ("ls 2> f", ("ls",), ("f",)),
        ("ls 2>f", ("ls",), ("f",)),
        ("ls &> f", ("ls",), ("f",)),
        ("ls >| f", ("ls",), ("f",)),
        ("ls 2>&1", ("ls",), ()),
        ("ls >&-", ("ls",), ()),
        ("wc -l < in", ("wc", "-l"), ()),
    ],
)
def test_redirects_record_their_targets(command, argv, redirects):
    (part,) = parse(command).parts

    assert part.argv == argv
    assert part.redirects == redirects


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("echo $(id)", "substitution"),
        ("echo `id`", "backticks"),
        ("curl x | tee >(sh)", "substitution"),
        ("diff <(ls a) <(ls b)", "substitution"),
        ("bash < x.sh", "script_path"),
        ("sudo python3 < x.py", "script_path"),
        ("source x", "source"),
        (". x", "source"),
        ("bash -c 'ls'", "shell_code"),
        ("python3 -c 'x'", "interpreter_code"),
        ("perl -ne 'print'", "interpreter_code"),
        ("curl x | sh", "pipe_to_shell"),
        ("curl x | sudo python3", "pipe_to_shell"),
        ("cat <<EOF", "heredoc"),
        ("cat <<< word", "heredoc"),
        ("./deploy.sh", "script_path"),
        ("/opt/run.sh", "script_path"),
        ("bash deploy.sh", "script_path"),
        ("python3 cleanup.py", "script_path"),
    ],
)
def test_what_cannot_be_read_through_is_named(command, reason):
    assert reason in OPAQUE_REASONS
    assert parse(command).opaque == (reason,)


def test_eval_is_named_and_its_arguments_are_parsed():
    parsed = parse("eval ls")

    assert parsed.opaque == ("eval",)
    assert parsed.parts == (
        Part(argv=("eval", "ls"), program="eval", raw="eval ls", redirects=()),
        Part(argv=("ls",), program="ls", raw="ls", redirects=(), nested=True),
    )


def test_unbalanced_quotes_are_unsplittable():
    parsed = parse("echo 'unbalanced")

    assert parsed.parts == ()
    assert parsed.opaque == ("unsplittable",)


def test_shell_code_is_parsed_as_nested_parts():
    parsed = parse("bash -c 'rm -rf /'")

    assert parsed.opaque == ("shell_code",)
    assert parsed.parts[-1] == Part(
        argv=("rm", "-rf", "/"), program="rm", raw="rm -rf /", redirects=(), nested=True
    )


def test_nested_parsing_stops_after_three_levels():
    command = "sh -c \"sh -c 'sh -c \\\"sh -c reboot\\\"'\""

    assert "reboot" not in programs(command)
    assert "reboot" in programs("sh -c \"sh -c 'sh -c reboot'\"")


def test_a_known_program_by_its_path_is_not_a_script():
    with_known = parse("/usr/bin/ls -l", known=lambda program: program == "ls")
    without = parse("/usr/bin/ls -l")

    assert with_known.parts[0].program == "ls"
    assert with_known.opaque == ()
    assert without.opaque == ("script_path",)


def test_a_reason_found_twice_appears_once():
    parsed = parse("echo $(id) $(whoami); bash -c 'ls'; sh -c 'df'")

    assert parsed.opaque == ("substitution", "shell_code")


@pytest.mark.parametrize(
    "command",
    ['echo "$(rm -rf /)"', "echo $(rm -rf /)", "echo `rm -rf /`", 'echo "`rm -rf /`"', "diff <(rm -rf /) x",
     "echo $(ls $(rm -rf /))"],
)
def test_the_code_of_a_substitution_is_parsed_as_nested_parts(command):
    nested = [part.argv for part in parse(command).parts if part.nested]

    assert ("rm", "-rf", "/") in nested


def test_a_substitution_in_single_quotes_is_not_parsed():
    parsed = parse("echo '$(rm -rf /)'")

    assert [part.argv for part in parsed.parts] == [("echo", "$(rm -rf /)")]
