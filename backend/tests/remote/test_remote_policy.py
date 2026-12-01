from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.inventory.models import Server, ServerGroup
from app.remote.policy import (
    SessionHours,
    SessionPolicy,
    allowed_at,
    apply_policy,
    clean_reason,
    first_refusal,
    hours_problem,
    local_time,
    policy_of,
)

# 2026-11-02 is a Monday.
MONDAY, FRIDAY, SATURDAY = 2, 6, 7


def hours(**fields) -> SessionHours:
    """Mon–Fri 08:00–18:00 in Africa/Cairo, with `fields` changed."""
    body = {"days": [1, 2, 3, 4, 5], "from": "08:00", "to": "18:00", "time_zone": "Africa/Cairo"}
    return SessionHours.model_validate(body | fields)


def at(day: int, hour: int, minute: int = 0, zone: str = "UTC") -> datetime:
    """An instant of November 2026, given in `zone`, as an aware datetime."""
    return datetime(2026, 11, day, hour, minute, tzinfo=ZoneInfo(zone))


# allowed_at: weekdays


def test_a_weekday_inside_the_hours_is_allowed():
    # 07:59 UTC is 09:59 or later in Cairo.
    assert allowed_at(hours(), at(MONDAY, 7, 59))


def test_a_saturday_is_refused():
    assert not allowed_at(hours(), at(SATURDAY, 12, 0, "Africa/Cairo"))


def test_the_start_is_allowed_and_the_end_is_refused():
    assert allowed_at(hours(), at(MONDAY, 8, 0, "Africa/Cairo"))
    assert not allowed_at(hours(), at(MONDAY, 7, 59, "Africa/Cairo"))
    assert allowed_at(hours(), at(MONDAY, 17, 59, "Africa/Cairo"))
    assert not allowed_at(hours(), at(MONDAY, 18, 0, "Africa/Cairo"))


# allowed_at: overnight hours belong to the day they start


def overnight() -> SessionHours:
    return hours(days=[5], **{"from": "22:00"}, to="06:00", time_zone="UTC")


def test_an_overnight_window_is_allowed_on_its_day_and_the_next_morning():
    assert allowed_at(overnight(), at(FRIDAY, 23, 0))
    assert allowed_at(overnight(), at(SATURDAY, 5, 59))


def test_an_overnight_window_is_refused_the_morning_before_and_the_next_evening():
    assert not allowed_at(overnight(), at(FRIDAY, 5, 0))
    assert not allowed_at(overnight(), at(SATURDAY, 22, 0))
    assert not allowed_at(overnight(), at(SATURDAY, 6, 0))


def test_a_sunday_night_window_runs_into_monday():
    sunday = hours(days=[7], **{"from": "22:00"}, to="06:00", time_zone="UTC")

    assert allowed_at(sunday, at(MONDAY, 3, 0))
    assert not allowed_at(sunday, at(MONDAY + 1, 3, 0))


# allowed_at: time zones


def test_one_instant_is_allowed_in_tokyo_and_refused_in_new_york():
    now = at(MONDAY, 1, 0)  # Monday 10:00 in Tokyo, Sunday 20:00 in New York

    assert allowed_at(hours(**{"from": "09:00"}, to="17:00", time_zone="Asia/Tokyo"), now)
    assert not allowed_at(hours(**{"from": "09:00"}, to="17:00", time_zone="America/New_York"), now)


def test_the_hour_that_repeats_at_the_clock_change_is_allowed_twice():
    # Europe/Berlin goes back from 03:00 CEST to 02:00 CET on Sunday 2026-10-25 at 01:00 UTC.
    berlin = hours(days=[7], **{"from": "02:00"}, to="03:00", time_zone="Europe/Berlin")

    assert allowed_at(berlin, datetime(2026, 10, 25, 0, 30, tzinfo=UTC))  # 02:30 CEST
    assert allowed_at(berlin, datetime(2026, 10, 25, 1, 30, tzinfo=UTC))  # 02:30 CET
    assert not allowed_at(berlin, datetime(2026, 10, 25, 2, 30, tzinfo=UTC))  # 03:30 CET


def test_no_hours_allow_any_time():
    assert allowed_at(None, at(SATURDAY, 3, 0))


def test_local_time_is_the_clock_of_the_time_zone():
    assert local_time(hours(time_zone="Asia/Tokyo"), at(MONDAY, 1, 5)) == "10:05"


# The shape of the hours


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"days": []}, "no_days"),
        ({"to": "08:00"}, "same_times"),
        ({"time_zone": "Mars/Base"}, "unknown_time_zone"),
        ({"time_zone": "../etc"}, "unknown_time_zone"),
    ],
)
def test_hours_problem_names_what_is_wrong(fields, problem):
    assert hours_problem(hours(**fields)) == problem


def test_good_hours_have_no_problem():
    assert hours_problem(hours()) is None
    assert hours_problem(overnight()) is None


def test_days_are_sorted_and_listed_once():
    assert hours(days=[5, 1, 1]).days == [1, 5]


@pytest.mark.parametrize(
    "fields",
    [{"days": [0]}, {"days": [8]}, {"from": "8:00"}, {"to": "24:00"}, {"time_zone": ""}, {"extra": True}],
)
def test_bad_hours_are_refused(fields):
    with pytest.raises(ValidationError):
        hours(**fields)


def test_from_is_read_and_written_by_its_alias():
    value = hours()

    assert value.from_ == "08:00"
    assert value.model_dump(by_alias=True) == {
        "days": [1, 2, 3, 4, 5],
        "from": "08:00",
        "to": "18:00",
        "time_zone": "Africa/Cairo",
    }


# The policy


def test_a_policy_has_defaults():
    policy = SessionPolicy()

    assert policy == SessionPolicy(
        require_reason=False, require_second_factor=False, hours=None, idle_minutes=15, recording_days=90
    )


def test_file_transfer_starts_off():
    assert SessionPolicy().file_transfer is False


def test_the_desktop_clipboard_and_drive_start_off():
    policy = SessionPolicy()

    assert (policy.desktop_clipboard, policy.desktop_drive) == (False, False)


@pytest.mark.parametrize("minutes", [0, 241])
def test_idle_minutes_outside_1_to_240_are_refused(minutes):
    with pytest.raises(ValidationError):
        SessionPolicy(idle_minutes=minutes)


def test_idle_minutes_of_1_and_240_pass():
    assert SessionPolicy(idle_minutes=1).idle_minutes == 1
    assert SessionPolicy(idle_minutes=240).idle_minutes == 240


@pytest.mark.parametrize("days", [0, 3651])
def test_recording_days_outside_1_to_3650_are_refused(days):
    with pytest.raises(ValidationError):
        SessionPolicy(recording_days=days)


def test_recording_days_of_1_and_3650_pass():
    assert SessionPolicy(recording_days=1).recording_days == 1
    assert SessionPolicy(recording_days=3650).recording_days == 3650


def test_a_policy_with_an_unknown_field_is_refused():
    with pytest.raises(ValidationError):
        SessionPolicy.model_validate({"idle": 5})


def group(**fields) -> ServerGroup:
    body = {
        "name": "Production",
        "session_require_reason": False,
        "session_require_second_factor": False,
        "session_hours": None,
        "session_idle_minutes": 15,
        "session_recording_days": 90,
        "session_file_transfer": False,
        "session_desktop_clipboard": False,
        "session_desktop_drive": False,
    }
    return ServerGroup(**(body | fields))


def test_a_policy_applied_to_a_group_is_read_back():
    policy = SessionPolicy(
        require_reason=True, require_second_factor=True, hours=hours(), idle_minutes=30, recording_days=30
    )
    production = group()

    apply_policy(production, policy)

    assert production.session_require_reason is True
    assert production.session_require_second_factor is True
    assert production.session_hours == {
        "days": [1, 2, 3, 4, 5],
        "from": "08:00",
        "to": "18:00",
        "time_zone": "Africa/Cairo",
    }
    assert production.session_idle_minutes == 30
    assert production.session_recording_days == 30
    assert policy_of(production) == policy


def test_policy_of_and_apply_policy_carry_file_transfer():
    production = group()

    apply_policy(production, SessionPolicy(file_transfer=True))

    assert production.session_file_transfer is True
    assert policy_of(production).file_transfer is True
    assert policy_of(group(session_file_transfer=False)).file_transfer is False


def test_policy_of_and_apply_policy_carry_the_desktop_switches():
    production = group()

    apply_policy(production, SessionPolicy(desktop_clipboard=True, desktop_drive=True))

    assert (production.session_desktop_clipboard, production.session_desktop_drive) == (True, True)
    assert (policy_of(production).desktop_clipboard, policy_of(production).desktop_drive) == (True, True)
    apply_policy(production, SessionPolicy(desktop_clipboard=True))
    assert (policy_of(production).desktop_clipboard, policy_of(production).desktop_drive) == (True, False)


def test_a_policy_without_hours_stores_none():
    production = group(session_hours={"days": [1], "from": "08:00", "to": "09:00", "time_zone": "UTC"})

    apply_policy(production, SessionPolicy())

    assert production.session_hours is None
    assert policy_of(production) == SessionPolicy()


@pytest.mark.parametrize(
    ("reason", "cleaned"), [(None, None), ("", None), ("   ", None), ("  ticket 42 \n", "ticket 42")]
)
def test_clean_reason_trims_and_drops_an_empty_reason(reason, cleaned):
    assert clean_reason(reason) == cleaned


# The first refusal of an attempt


def server(**fields) -> Server:
    """A Linux server with a pinned key that allows `ops`, with `fields` changed."""
    body = {
        "id": uuid4(),
        "server_group_id": uuid4(),
        "name": "db-01",
        "address": "10.0.0.1",
        "port": 22,
        "os": "linux",
        "host_key": "ssh-ed25519 AAAA",
        "host_key_pinned_at": at(MONDAY, 0),
        "host_key_changed_at": None,
        "connection_settings": {"username": "megoo", "terminal_accounts": ["ops", "deploy"]},
    }
    return Server(**(body | fields))


STRICT = SessionPolicy(require_reason=True, require_second_factor=True, hours=hours())
INSIDE = at(MONDAY, 10, 0, "Africa/Cairo")


def attempt(**fields) -> str | None:
    """The first refusal of an attempt that passes every check, with `fields` changed."""
    body = {
        "server": server(),
        "account": "ops",
        "open_count": 0,
        "max_open": 10,
        "policy": STRICT,
        "reason": "ticket 42",
        "fresh": True,
        "now": INSIDE,
    }
    return first_refusal(**(body | fields))


def test_an_attempt_that_passes_every_check_is_not_refused():
    assert attempt() is None


def test_a_relaxed_policy_needs_no_reason_code_nor_hours():
    assert attempt(policy=SessionPolicy(), reason=None, fresh=False, now=at(SATURDAY, 3, 0)) is None


@pytest.mark.parametrize(
    ("fields", "refusal"),
    [
        ({"server": server(os="windows")}, "not_an_ssh_server"),
        ({"server": server(host_key=None, host_key_pinned_at=None)}, "host_key_not_pinned"),
        ({"server": server(host_key_changed_at=at(MONDAY, 1))}, "host_key_changed"),
        ({"account": "root"}, "account_not_allowed"),
        ({"server": server(connection_settings={"username": "megoo"})}, "account_not_allowed"),
        ({"open_count": 10}, "too_many_sessions"),
        ({"now": at(SATURDAY, 12, 0, "Africa/Cairo")}, "outside_allowed_hours"),
        ({"reason": None}, "reason_required"),
        ({"reason": "   "}, "reason_required"),
        ({"fresh": False}, "second_factor_required"),
    ],
)
def test_each_refusal_is_named(fields, refusal):
    assert attempt(**fields) == refusal


def test_an_open_count_under_the_limit_passes():
    assert attempt(open_count=9) is None


def test_when_several_checks_fail_the_first_in_order_is_named():
    late = {"reason": None, "fresh": False, "now": at(SATURDAY, 12, 0, "Africa/Cairo")}

    assert attempt(**late) == "outside_allowed_hours"
    assert attempt(**late, open_count=10) == "too_many_sessions"
    assert attempt(**late, open_count=10, account="nobody") == "account_not_allowed"
    assert attempt(**late, open_count=10, account="nobody", server=server(os="windows")) == "not_an_ssh_server"
    assert attempt(reason=None, fresh=False) == "reason_required"
