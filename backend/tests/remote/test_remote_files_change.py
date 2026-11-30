"""PUT /api/remote-sessions/{id}/files/text, POST /files/rename and POST /files/delete: the editor saves a file in
place, and a file, a folder or a link is renamed or deleted. Each is a sftp.edited, sftp.renamed or sftp.deleted
event; a file's event holds its hash, taken before the rename or the delete."""

import hashlib

import pytest
from auth_helpers import events
from files_helpers import container_sha256, files_terminal, files_url, scratch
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


@pytest.fixture
def folder(fake_server):
    with scratch(fake_server) as made:
        yield made


def run(fake_server, script: str, *args: str, user: str = "ops") -> str:
    done = fake_server.exec("sh", "-c", script, "sh", *args, user=user)
    assert done.returncode == 0, done.stderr
    return done.stdout


def exists(fake_server, path: str) -> bool:
    return fake_server.exec("test", "-e", path, user="ops").returncode == 0 or is_link(fake_server, path)


def is_link(fake_server, path: str) -> bool:
    return fake_server.exec("test", "-L", path, user="ops").returncode == 0


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def save(terminal, path: str, content: str, expected: str, overwrite: bool | None = None):
    browser, session_id = terminal
    body = {"path": path, "content": content, "expected_sha256": expected}
    if overwrite is not None:
        body["overwrite"] = overwrite
    return await browser.put(files_url(session_id, "/text"), json=body)


async def rename(terminal, path: str, new_path: str):
    browser, session_id = terminal
    return await browser.post(files_url(session_id, "/rename"), json={"path": path, "new_path": new_path})


async def delete(terminal, path: str):
    browser, session_id = terminal
    return await browser.post(files_url(session_id, "/delete"), json={"path": path})


def failures(found) -> list[tuple[str, str]]:
    return [(event.result, event.result_detail["reason"]) for event in found]


# Edit


async def test_a_save_writes_in_place_and_records_before_and_after(terminal, folder, fake_server):
    _, session_id = terminal
    path = f"{folder}/a.txt"
    run(fake_server, 'printf "old\\n" > "$1" && chmod 640 "$1"', path)
    before = container_sha256(fake_server, path)

    answer = await save(terminal, path, "new text\n", before)

    assert answer.status_code == 200, answer.text
    after = sha(b"new text\n")
    body = answer.json()
    assert (body["path"], body["size"], body["sha256"]) == (path, 9, after)
    assert body["modified"] is not None
    assert run(fake_server, 'cat "$1"', path) == "new text\n"
    assert run(fake_server, "stat -c '%a %U' \"$1\"", path).strip() == "640 ops"
    assert container_sha256(fake_server, path) == after
    (event,) = await events("sftp.edited")
    assert event.result == "success"
    detail = event.result_detail
    assert (detail["path"], detail["kind"], detail["size"], detail["sha256"]) == (path, "file", 9, after)
    assert detail["before"] == {"size": 4, "sha256": before}
    assert detail["account"] == "ops"
    assert "overwrite" not in detail
    assert event.context["remote_session"] == str(session_id)


async def test_a_stale_hash_is_409_changed_on_server_with_a_failed_event(terminal, folder, fake_server):
    path = f"{folder}/a.txt"
    run(fake_server, 'printf "changed\\n" > "$1"', path)
    current = container_sha256(fake_server, path)

    refused = await save(terminal, path, "mine\n", sha(b"opened\n"))

    assert (refused.status_code, refused.json()) == (409, {"detail": "changed_on_server"})
    assert failures(await events("sftp.edited")) == [("failure", "changed_on_server")]
    assert run(fake_server, 'cat "$1"', path) == "changed\n"

    forced = await save(terminal, path, "mine\n", sha(b"opened\n"), overwrite=True)

    assert forced.status_code == 200, forced.text
    assert run(fake_server, 'cat "$1"', path) == "mine\n"
    _, event = await events("sftp.edited")
    assert event.result == "success"
    assert event.result_detail["overwrite"] is True
    assert event.result_detail["before"] == {"size": 8, "sha256": current}
    assert event.result_detail["sha256"] == sha(b"mine\n")


async def test_the_same_content_is_409_no_change_without_event(terminal, folder, fake_server):
    path = f"{folder}/a.txt"
    run(fake_server, 'printf "same\\n" > "$1"', path)

    answer = await save(terminal, path, "same\n", sha(b"same\n"))

    assert (answer.status_code, answer.json()) == (409, {"detail": "no_change"})
    assert await events("sftp.edited") == []


async def test_over_1_mib_is_413_too_large(terminal, folder, fake_server):
    path = f"{folder}/a.txt"
    run(fake_server, 'printf "x" > "$1"', path)

    too_long = await save(terminal, path, "x" * 1_048_577, sha(b"x"))
    too_large = await save(terminal, path, "é" * 1_048_000, sha(b"x"))

    assert too_long.status_code == 422
    assert (too_large.status_code, too_large.json()) == (413, {"detail": "too_large"})
    assert failures(await events("sftp.edited")) == [("failure", "too_large")]
    assert run(fake_server, 'cat "$1"', path) == "x"


async def test_permission_denied_is_a_failed_event(terminal, folder, fake_server):
    path = f"{folder}/root.txt"
    run(fake_server, 'printf "root\\n" > "$1" && chmod 644 "$1"', path, user="root")

    answer = await save(terminal, path, "ops was here\n", sha(b"root\n"))

    assert (answer.status_code, answer.json()) == (403, {"detail": "permission_denied"})
    (event,) = await events("sftp.edited")
    assert (event.result, event.result_detail["reason"], event.result_detail["path"]) == (
        "failure", "permission_denied", path
    )
    assert run(fake_server, 'cat "$1"', path) == "root\n"


# Rename


async def test_a_rename_records_path_new_path_and_the_hash_of_the_file(terminal, folder, fake_server):
    path, new_path = f"{folder}/a.txt", f"{folder}/b.txt"
    run(fake_server, 'printf "content" > "$1"', path)
    sha256 = container_sha256(fake_server, path)

    answer = await rename(terminal, path, f"{folder}/x/../b.txt")

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"path": path, "new_path": new_path}
    assert not exists(fake_server, path)
    assert container_sha256(fake_server, new_path) == sha256
    (event,) = await events("sftp.renamed")
    assert event.result == "success"
    detail = event.result_detail
    assert (detail["path"], detail["new_path"], detail["kind"], detail["size"], detail["sha256"]) == (
        path, new_path, "file", 7, sha256
    )
    assert detail["account"] == "ops"


async def test_an_existing_target_is_409_exists_and_nothing_moves(terminal, folder, fake_server):
    run(fake_server, 'cd "$1" && printf a > a.txt && printf b > b.txt', folder)

    answer = await rename(terminal, f"{folder}/a.txt", f"{folder}/b.txt")

    assert (answer.status_code, answer.json()) == (409, {"detail": "exists"})
    assert failures(await events("sftp.renamed")) == [("failure", "exists")]
    assert run(fake_server, 'cat "$1/a.txt" "$1/b.txt"', folder) == "ab"


async def test_a_folder_and_a_link_are_renamed_without_a_hash(terminal, folder, fake_server):
    run(fake_server, 'cd "$1" && mkdir d && printf a > a.txt && ln -s a.txt l', folder)

    moved_folder = await rename(terminal, f"{folder}/d", f"{folder}/e")
    moved_link = await rename(terminal, f"{folder}/l", f"{folder}/m")

    assert moved_folder.status_code == 200, moved_folder.text
    assert moved_link.status_code == 200, moved_link.text
    assert is_link(fake_server, f"{folder}/m")
    assert run(fake_server, 'test -d "$1/e" && cat "$1/a.txt"', folder) == "a"
    first, second = await events("sftp.renamed")
    assert (first.result_detail["kind"], first.result_detail["sha256"]) == ("folder", None)
    assert first.result_detail["new_path"] == f"{folder}/e"
    assert (second.result_detail["kind"], second.result_detail["sha256"]) == ("link", None)
    assert second.result_detail["link_target"] == "a.txt"
    assert second.result_detail["new_path"] == f"{folder}/m"


async def test_a_file_whose_hash_fails_is_not_renamed_502_hash_failed(terminal, folder, fake_server):
    path = f"{folder}/secret"
    run(fake_server, 'printf "x" > "$1" && chmod 200 "$1"', path)

    answer = await rename(terminal, path, f"{folder}/other")

    assert (answer.status_code, answer.json()) == (502, {"detail": "hash_failed"})
    (event,) = await events("sftp.renamed")
    assert (event.result, event.result_detail["reason"], event.result_detail["sha256"]) == (
        "failure", "hash_failed", None
    )
    assert exists(fake_server, path)
    assert not exists(fake_server, f"{folder}/other")


# Delete


async def test_a_delete_records_the_hash_and_removes_the_file(terminal, folder, fake_server):
    path = f"{folder}/a.txt"
    run(fake_server, 'printf "content" > "$1"', path)
    sha256 = container_sha256(fake_server, path)

    answer = await delete(terminal, f"{folder}/./a.txt")

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"path": path}
    assert not exists(fake_server, path)
    (event,) = await events("sftp.deleted")
    assert event.result == "success"
    detail = event.result_detail
    assert (detail["path"], detail["kind"], detail["size"], detail["sha256"]) == (path, "file", 7, sha256)


async def test_an_empty_folder_is_deleted_and_a_full_one_is_409_not_empty(terminal, folder, fake_server):
    run(fake_server, 'cd "$1" && mkdir empty full && touch full/a', folder)

    emptied = await delete(terminal, f"{folder}/empty")
    full = await delete(terminal, f"{folder}/full")

    assert emptied.status_code == 200, emptied.text
    assert (full.status_code, full.json()) == (409, {"detail": "not_empty"})
    assert not exists(fake_server, f"{folder}/empty")
    assert exists(fake_server, f"{folder}/full/a")
    first, second = await events("sftp.deleted")
    assert (first.result, first.result_detail["kind"], first.result_detail["sha256"]) == ("success", "folder", None)
    assert (second.result, second.result_detail["reason"], second.result_detail["kind"]) == (
        "failure", "not_empty", "folder"
    )


async def test_a_link_is_deleted_itself_with_its_target_in_the_event(terminal, folder, fake_server):
    run(fake_server, 'cd "$1" && printf a > a.txt && ln -s a.txt l', folder)

    answer = await delete(terminal, f"{folder}/l")

    assert answer.status_code == 200, answer.text
    assert not exists(fake_server, f"{folder}/l")
    assert run(fake_server, 'cat "$1/a.txt"', folder) == "a"
    (event,) = await events("sftp.deleted")
    detail = event.result_detail
    assert (event.result, detail["kind"], detail["sha256"], detail["link_target"]) == (
        "success", "link", None, "a.txt"
    )


async def test_a_device_is_409_not_a_file(terminal):
    answer = await delete(terminal, "/dev/null")

    assert (answer.status_code, answer.json()) == (409, {"detail": "not_a_file"})
    (event,) = await events("sftp.deleted")
    assert (event.result, event.result_detail["reason"], event.result_detail["kind"]) == (
        "failure", "not_a_file", "other"
    )


async def test_permission_denied_is_a_failed_delete_event(terminal, fake_server):
    answer = await delete(terminal, "/etc/hostname")

    assert (answer.status_code, answer.json()) == (403, {"detail": "permission_denied"})
    (event,) = await events("sftp.deleted")
    assert (event.result, event.result_detail["reason"], event.result_detail["path"]) == (
        "failure", "permission_denied", "/etc/hostname"
    )
    assert fake_server.exec("test", "-e", "/etc/hostname").returncode == 0


@pytest.mark.parametrize("action", ["edit", "rename", "delete"])
async def test_each_action_moves_the_idle_clock(terminal, folder, fake_server, action):
    _, session_id = terminal
    path = f"{folder}/a.txt"
    run(fake_server, 'printf "x" > "$1"', path)
    live_session = live.get(session_id)
    before = live_session.last_active

    if action == "edit":
        answer = await save(terminal, path, "y", sha(b"x"))
    elif action == "rename":
        answer = await rename(terminal, path, f"{folder}/b.txt")
    else:
        answer = await delete(terminal, path)

    assert answer.status_code == 200, answer.text
    assert live_session.last_active > before
