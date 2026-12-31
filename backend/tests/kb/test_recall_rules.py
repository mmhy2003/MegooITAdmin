"""The rules that decide what an agent is given before a task: the servers a message names, the terms worth searching
for, the floor for weak matches, and the cut of a long entry."""

from uuid import uuid4

import pytest

from app.kb.recall import CUT, MAX_NAMED, cut, recall_terms, servers_in, strong
from app.kb.search import Hit

WEB = uuid4()


def texts(message, names=()):
    return [term.text for term in recall_terms(message, names)]


def hit(**strength):
    return Hit(entry_id=uuid4(), score=1.0, words=True, meaning=True, passage=None, **strength)


@pytest.mark.parametrize("message", ["web-01 is slow.", "Is it WEB-01?", "One server (web-01) is slow", "See web-01."])
def test_a_server_is_found_by_its_whole_name(message):
    assert servers_in(message, {"web-01": WEB}) == [WEB]


@pytest.mark.parametrize("message", ["web-012 is slow", "my-web-01 is slow", "web-01.example.com is slow", "hello"])
def test_a_part_of_another_name_is_no_server(message):
    assert servers_in(message, {"web-01": WEB}) == []


def test_a_full_domain_name_is_that_server_only():
    full = uuid4()
    assert servers_in("web-01.example.com is slow", {"web-01": WEB, "web-01.example.com": full}) == [full]


def test_servers_keep_the_messages_order_and_stop_at_five():
    names = {f"web-0{n}": uuid4() for n in range(1, 8)}
    message = "web-07 web-03 web-01 web-02 web-06 web-05 web-04 web-07"
    assert servers_in(message, names) == [names[name] for name in message.split()[:5]]
    assert MAX_NAMED == 5


@pytest.mark.parametrize("message", ["hello", "Please check the server", "", "-- ?!"])
def test_common_words_give_no_term(message):
    assert texts(message) == []


def test_a_named_servers_name_is_no_term():
    assert texts("nginx on Web-01 is slow", ["web-01"]) == ["nginx", "slow"]


def test_code_terms_come_first_and_each_term_once():
    assert texts("disk at 90\nENOSPC on the disk\nORA-12541") == ["enospc", "ora 12541", "disk", "90"]


def test_a_code_at_the_end_of_a_long_line_is_kept():
    found = texts(" ".join(f"word{'x' * n}" for n in range(100)) + " ORA-12541")
    assert (found[0], len(found)) == ("ora 12541", 32)


@pytest.mark.parametrize("strength", [{"code": True}, {"rare": 2}, {"distance": 0.4}])
def test_a_strong_match(strength):
    assert strong(hit(**strength))


@pytest.mark.parametrize("strength", [{"rare": 1}, {"distance": 0.41}, {}])
def test_a_weak_match(strength):
    assert not strong(hit(**strength))


def test_a_long_text_is_cut_and_says_how_to_read_the_rest():
    entry_id = uuid4()
    assert cut("x" * 4000, entry_id) == "x" * 4000
    short = cut("x" * 4001, entry_id)
    assert short.endswith(f"Read the rest with kb_read, entry_id {entry_id}.")
    assert len(short) <= CUT == 4000
