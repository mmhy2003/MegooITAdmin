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


def test_ensure_key_is_gone(capsys):
    with pytest.raises(SystemExit):
        cli.main(["ensure-key"])
    assert "invalid choice: 'ensure-key'" in capsys.readouterr().err
