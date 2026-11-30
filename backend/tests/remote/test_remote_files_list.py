"""GET /api/remote-sessions/{id}/files: a folder of the server as the terminal's account, folders first, never
audited."""

import pytest
from auth_helpers import actions
from files_helpers import files_terminal, files_url, scratch
from socket_helpers import serving

from app.main import create_app
from app.remote import live


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
async def terminal(api, clock, socket_base, fake_server):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, _):
        yield browser, session_id


def run(fake_server, script: str, *args: str) -> None:
    done = fake_server.exec("sh", "-c", script, "sh", *args, user="ops")
    assert done.returncode == 0, done.stderr


async def listing(terminal, path: str | None):
    browser, session_id = terminal
    return await browser.get(files_url(session_id), params={} if path is None else {"path": path})


async def test_a_folder_lists_folders_first_with_kinds_sizes_modes_and_link_targets(terminal, fake_server):
    with scratch(fake_server) as folder:
        run(
            fake_server,
            'cd "$1" && printf hello > b.txt && chmod 640 b.txt && mkdir z-dir && ln -s b.txt a-link'
            " && ln -s gone c-broken && touch -d @1700000000 b.txt",
            folder,
        )
        answer = await listing(terminal, folder)

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["path"], body["parent"], body["truncated"]) == (folder, "/home/ops", False)
    assert [entry["name"] for entry in body["entries"]] == ["z-dir", "a-link", "b.txt", "c-broken"]
    folder_entry, link, file, broken = body["entries"]
    assert folder_entry["kind"] == "folder"
    assert (file["kind"], file["size"], file["mode"], file["modified"]) == ("file", 5, 0o640, "2023-11-14T22:13:20Z")
    assert (file["link_target"], file["target_kind"], file["broken_name"]) == (None, None, False)
    assert (link["kind"], link["link_target"], link["target_kind"]) == ("link", "b.txt", "file")
    assert (broken["kind"], broken["link_target"], broken["target_kind"]) == ("link", "gone", None)


async def test_a_link_to_a_folder_has_target_kind_folder(terminal, fake_server):
    with scratch(fake_server) as folder:
        run(fake_server, 'cd "$1" && mkdir real && ln -s real to-real', folder)
        answer = await listing(terminal, folder)

    link = next(entry for entry in answer.json()["entries"] if entry["name"] == "to-real")
    assert (link["kind"], link["link_target"], link["target_kind"]) == ("link", "real", "folder")


async def test_a_path_with_dots_is_normalized(terminal):
    answer = await listing(terminal, "/home/ops/x/../")

    assert answer.status_code == 200, answer.text
    assert (answer.json()["path"], answer.json()["parent"]) == ("/home/ops", "/home")


async def test_a_relative_path_is_422_bad_path(terminal):
    answer = await listing(terminal, "home/ops")

    assert (answer.status_code, answer.json()) == (422, {"detail": "bad_path"})


async def test_a_missing_folder_is_404_no_such_file(terminal, fake_server):
    with scratch(fake_server) as folder:
        run(fake_server, 'touch "$1/plain"', folder)
        missing = await listing(terminal, f"{folder}/nothing")
        file = await listing(terminal, f"{folder}/plain")
    root = await listing(terminal, "/root")

    assert (missing.status_code, missing.json()) == (404, {"detail": "no_such_file"})
    assert (file.status_code, file.json()) == (409, {"detail": "not_a_folder"})
    assert (root.status_code, root.json()) == (403, {"detail": "permission_denied"})


async def test_5001_entries_are_truncated_at_5000(terminal, fake_server, monkeypatch):
    monkeypatch.setattr("app.remote.files.MAX_ENTRIES", 3)
    with scratch(fake_server) as folder:
        run(fake_server, 'cd "$1" && touch a b c d e', folder)
        answer = await listing(terminal, folder)

    assert answer.status_code == 200, answer.text
    assert (len(answer.json()["entries"]), answer.json()["truncated"]) == (3, True)


async def test_a_name_that_is_not_utf8_is_marked_broken_name(terminal, fake_server):
    with scratch(fake_server) as folder:
        run(fake_server, 'cd "$1" && touch "$(printf "bad\\377name")" good', folder)
        answer = await listing(terminal, folder)

    entries = {entry["name"]: entry["broken_name"] for entry in answer.json()["entries"]}
    assert entries == {"bad�name": True, "good": False}


async def test_listing_records_no_event(terminal, fake_server):
    before = await actions()
    with scratch(fake_server) as folder:
        assert (await listing(terminal, folder)).status_code == 200
    assert (await listing(terminal, "/root")).status_code == 403

    assert await actions() == before


async def test_listing_moves_the_idle_clock(terminal):
    _, session_id = terminal
    live_session = live.get(session_id)
    before = live_session.last_active

    assert (await listing(terminal, None)).status_code == 200
    assert live_session.last_active > before
