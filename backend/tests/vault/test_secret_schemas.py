import typing
import uuid

import pytest
from pydantic import ValidationError

from app.vault import actions
from app.vault.crypto import MAX_VALUE_SIZE
from app.vault.models import SECRET_TYPES
from app.vault.schemas import SecretIn, SecretOut, SecretPatch, SecretType, ValueIn

CANARY = "canary"


def secret_in(**fields) -> SecretIn:
    return SecretIn.model_validate({"name": "db.main", "type": "password", "value": "hunter2-canary", **fields})


def refusal(value: str) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        ValueIn.model_validate({"value": value, "rotate_by": None})
    return caught.value


def refused_secret_in(value: str) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        secret_in(value=value)
    return caught.value


REFUSED = {
    "short": CANARY + "7",
    "short besides whitespace": "  " + CANARY + "7  ",
    "nul": CANARY + "\x00" + "padding",
    "too long": CANARY + "x" * (MAX_VALUE_SIZE + 1 - len(CANARY)),
}


@pytest.mark.parametrize("value", REFUSED.values(), ids=REFUSED.keys())
def test_a_bad_value_is_refused_without_being_quoted(value):
    for exc in refusal(value), refused_secret_in(value):
        assert CANARY not in str(exc)
        assert CANARY not in repr(exc.errors())
        assert CANARY not in exc.json()


def test_the_7_byte_value_and_its_padded_form_are_refused():
    refusal("abcdefg")
    refusal("  abcdefg  ")


def test_an_8_byte_value_passes():
    assert ValueIn.model_validate({"value": "abcdefgh", "rotate_by": None}).value.get_secret_value() == "abcdefgh"


def test_a_nul_is_refused():
    refusal("abcd\x00efgh")


def test_the_size_limit_is_inclusive():
    assert MAX_VALUE_SIZE == 65536
    ValueIn.model_validate({"value": "x" * 65536, "rotate_by": None})
    refusal("x" * 65537)


def test_a_value_is_counted_in_bytes():
    ValueIn.model_validate({"value": "é" * 4, "rotate_by": None})
    refusal("é" * 3)


def test_the_repr_of_a_new_secret_hides_its_value():
    secret = secret_in()
    assert "hunter2-canary" not in repr(secret)
    assert "hunter2-canary" not in str(secret)
    assert secret.value.get_secret_value() == "hunter2-canary"


@pytest.mark.parametrize("name", ["db", "DB.main-1_x", "a" * 64])
def test_a_good_name_passes(name):
    assert secret_in(name=name).name == name


@pytest.mark.parametrize("name", ["", "a" * 65, "db main", "db/main", "ünï"])
def test_a_bad_name_is_refused(name):
    with pytest.raises(ValidationError):
        secret_in(name=name)


@pytest.mark.parametrize("env_var", ["DB_PASSWORD", "_x", "a" * 64])
def test_a_good_env_var_passes(env_var):
    assert secret_in(env_var=env_var).env_var == env_var


@pytest.mark.parametrize("env_var", ["", "1DB", "DB-PASS", "DB PASS", "a" * 65])
def test_a_bad_env_var_is_refused(env_var):
    with pytest.raises(ValidationError):
        secret_in(env_var=env_var)
    with pytest.raises(ValidationError):
        SecretPatch.model_validate({"env_var": env_var})


def test_a_description_is_at_most_500_characters():
    assert secret_in(description=" " + "d" * 500 + " ").description == "d" * 500
    with pytest.raises(ValidationError):
        secret_in(description="d" * 501)
    with pytest.raises(ValidationError):
        SecretPatch.model_validate({"description": "d" * 501})


def test_a_patch_knows_which_fields_were_sent():
    assert SecretPatch.model_validate({"rotate_by": None}).model_fields_set == {"rotate_by"}


def test_a_rotation_needs_rotate_by_even_if_null():
    with pytest.raises(ValidationError):
        ValueIn.model_validate({"value": "abcdefgh"})
    assert ValueIn.model_validate({"value": "abcdefgh", "rotate_by": None}).rotate_by is None


def test_a_new_secret_has_defaults():
    secret = secret_in()
    assert (secret.group_id, secret.description, secret.env_var, secret.rotate_by, secret.server_ids) == (
        None, None, None, None, []
    )
    group = uuid.uuid4()
    assert secret_in(group_id=str(group)).group_id == group


def test_an_unknown_type_is_refused():
    with pytest.raises(ValidationError):
        secret_in(type="certificate")


def test_the_secret_body_has_no_value_field():
    assert [name for name in SecretOut.model_fields if "value" in name] == ["value_set_at"]


def test_the_secret_types_match_the_database():
    assert typing.get_args(SecretType) == SECRET_TYPES


def test_the_action_names():
    assert (
        actions.SECRET_CREATED,
        actions.SECRET_CHANGED,
        actions.SECRET_ROTATED,
        actions.SECRET_GRANTS_CHANGED,
        actions.SECRET_DELETED,
    ) == ("secret.created", "secret.changed", "secret.rotated", "secret.grants_changed", "secret.deleted")
