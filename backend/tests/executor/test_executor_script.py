import subprocess

import pytest

from app.executor.script import NotExportable, build_script

SHELLS = ["sh", "bash"]


def run(shell: str, script: bytes) -> bytes:
    done = subprocess.run([shell, "-s"], input=script, capture_output=True, timeout=10, check=True)
    return done.stdout


def test_the_script_has_its_exact_bytes():
    script = build_script([("A", b"x'y")], 'echo "$A"')

    assert script == b"export A='x'\\''y'\neval 'echo \"$A\"' </dev/null 2>&1\n"


def test_without_exports_the_script_is_the_eval_alone():
    assert build_script([], "uptime") == b"eval 'uptime' </dev/null 2>&1\n"


@pytest.mark.parametrize("shell", SHELLS)
def test_a_hard_value_comes_out_of_a_real_shell_unchanged(shell):
    value = b"a'b\"c$d\\e\nf\xff\xfe g"

    assert run(shell, build_script([("V", value)], 'printf %s "$V"')) == value


@pytest.mark.parametrize("shell", SHELLS)
def test_a_command_with_quotes_and_lines_runs_as_written(shell):
    command = "printf '%s\\n' \"it's\"\necho 'two'"

    assert run(shell, build_script([], command)) == b"it's\ntwo\n"


def test_a_command_that_reads_stdin_reads_nothing_of_the_script():
    script = build_script([("V", b"secret-value-1")], "cat; echo done")

    assert run("bash", script) == b"done\n"


def test_a_nul_byte_is_refused_without_the_value_in_the_message():
    with pytest.raises(NotExportable) as caught:
        build_script([("V", b"secret\0value")], "true")

    assert "V" in str(caught.value)
    assert "secret" not in str(caught.value)
    assert isinstance(caught.value, ValueError)


@pytest.mark.parametrize("name", ["1A", "A-B"])
def test_a_bad_name_is_refused(name):
    with pytest.raises(ValueError):
        build_script([(name, b"x")], "true")
