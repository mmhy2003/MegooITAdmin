import copy
import json
import pickle

import pytest

from app.vault.value import SecretValue

VALUE = b"hunter2-canary"


def test_str_repr_and_format_show_three_stars():
    value = SecretValue(VALUE)
    assert str(value) == "***"
    assert repr(value) == "SecretValue(***)"
    assert f"{value}" == "***"
    assert f"{value:>20}" == "***"
    assert "%s" % value == "***"
    assert "%r" % value == "SecretValue(***)"


def test_reveal_returns_the_bytes():
    assert SecretValue(VALUE).reveal() == VALUE
    assert SecretValue(bytearray(VALUE)).reveal() == VALUE
    assert type(SecretValue(bytearray(VALUE)).reveal()) is bytes


def test_only_bytes_are_accepted():
    for not_bytes in ("hunter2", 42, None, memoryview(VALUE)):
        with pytest.raises(TypeError):
            SecretValue(not_bytes)  # type: ignore[arg-type]


def test_pickle_is_refused():
    value = SecretValue(VALUE)
    for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
        with pytest.raises(TypeError):
            pickle.dumps(value, protocol=protocol)


def test_json_is_refused():
    value = SecretValue(VALUE)
    with pytest.raises(TypeError):
        json.dumps(value)
    assert json.dumps({"v": value}, default=str) == '{"v": "***"}'


def test_copy_and_deepcopy_are_refused():
    value = SecretValue(VALUE)
    with pytest.raises(TypeError):
        copy.copy(value)
    with pytest.raises(TypeError):
        copy.deepcopy(value)
    with pytest.raises(TypeError):
        copy.deepcopy({"v": value})


def test_reading_the_state_is_refused():
    value = SecretValue(VALUE)
    with pytest.raises(TypeError):
        value.__getstate__()


def test_equal_values_compare_equal_and_are_unhashable():
    assert SecretValue(VALUE) == SecretValue(VALUE)
    assert SecretValue(VALUE) != SecretValue(b"other")
    assert SecretValue(VALUE) != VALUE
    with pytest.raises(TypeError):
        hash(SecretValue(VALUE))
    with pytest.raises(TypeError):
        {SecretValue(VALUE)}


def test_an_exception_message_shows_three_stars():
    value = SecretValue(VALUE)
    with pytest.raises(ValueError) as caught:
        raise ValueError(f"cannot use {value}", value)
    assert str(caught.value) == "('cannot use ***', SecretValue(***))"
    assert VALUE.decode() not in str(caught.value)
    assert VALUE.decode() not in repr(caught.value)
