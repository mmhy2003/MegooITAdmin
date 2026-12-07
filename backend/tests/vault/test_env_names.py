import pytest

from app.vault.env_names import RESERVED, RESERVED_PREFIXES, is_reserved


def mixed(name: str) -> str:
    return "".join(c.lower() if i % 2 else c.upper() for i, c in enumerate(name))


@pytest.mark.parametrize("name", sorted(RESERVED))
def test_a_reserved_name_is_reserved_in_any_case(name):
    assert is_reserved(name.upper())
    assert is_reserved(name.lower())
    assert is_reserved(mixed(name))


@pytest.mark.parametrize("prefix", RESERVED_PREFIXES)
def test_a_name_with_a_reserved_prefix_is_reserved(prefix):
    assert is_reserved(prefix + "X")
    assert is_reserved((prefix + "X").lower())


@pytest.mark.parametrize("name", ["DB_PASSWORD", "API_TOKEN", "MY_PATH", "GITHUB_TOKEN", "TERMINAL_ID"])
def test_an_ordinary_name_is_not_reserved(name):
    assert not is_reserved(name)
