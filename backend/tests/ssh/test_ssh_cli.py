import pytest
from conftest import owner_call

from app.ssh import cli


async def test_public_key_prints_the_stored_line(vault_door, platform_ssh_key, capsys):
    assert await cli.public_key() == 0
    assert capsys.readouterr().out == platform_ssh_key.public_line + "\n"


async def test_public_key_without_a_stored_key_says_the_executor_makes_it(vault_door, capsys):
    # The vault_door fixture puts the session's key row back for the next test.
    await owner_call("DELETE FROM platform_ssh_keys")
    assert await cli.public_key() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "The platform's SSH key is not made yet: the executor makes it at its first start.\n"


async def test_public_key_commands_prints_the_commands_line(vault_door, commands_ssh_key, capsys):
    assert await cli.public_key(commands=True) == 0
    assert capsys.readouterr().out == commands_ssh_key.public_line + "\n"


def test_public_key_takes_commands(monkeypatch: pytest.MonkeyPatch):
    asked = []

    async def run(commands: bool) -> int:
        asked.append(commands)
        return 0

    monkeypatch.setattr(cli, "_run", run)
    assert cli.main(["public-key", "--commands"]) == 0
    assert cli.main(["public-key"]) == 0
    assert asked == [True, False]


async def test_public_key_commands_without_a_stored_key_says_the_executor_makes_it(vault_door, capsys):
    # The vault_door fixture puts the session's commands key back for the next test.
    await owner_call("DELETE FROM platform_ssh_keys WHERE purpose = 'commands'")
    assert await cli.public_key(commands=True) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "The commands key is not made yet: the executor makes it at its start.\n"


def test_ensure_key_is_gone(capsys):
    with pytest.raises(SystemExit):
        cli.main(["ensure-key"])
    assert "invalid choice: 'ensure-key'" in capsys.readouterr().err
