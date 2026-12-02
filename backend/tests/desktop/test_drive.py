"""A desktop's shared drive folder: made empty under DESKTOP_DRIVE_DIR when an RDP desktop of a group with the drive
switch opens, given to guacd, and deleted when the desktop ends, also when it fails before its first frame. Its paths
stay inside it and never pass a link; at most three transfers run at once; and leftovers of a backend that stopped are
removed at start-up."""

import os
import stat
import uuid
from pathlib import Path

import pytest
from auth_helpers import make_group, signed_in
from collector_helpers import eventually
from desktop_helpers import desktop_server, frames_until, next_text, open_desktop
from remote_helpers import set_policy
from socket_helpers import connect, serving

from app.auth.sessions import COOKIE
from app.core.config import Settings, get_settings
from app.desktop import guac
from app.desktop.drive import MAX_TRANSFERS, SessionDrive, sweep_leftovers
from app.desktop.drive_router import _place
from app.main import create_app
from app.remote import live
from app.remote.files import BadPath, TooManyTransfers
from app.remote.policy import SessionPolicy

PATH = "/api/ws/desktop"
OWNER = "owner@example.com"


# The folder and its paths.


def test_create_makes_a_new_empty_folder_for_the_group(tmp_path):
    drive = SessionDrive.create(tmp_path)

    assert drive.root.parent == tmp_path and drive.root.is_dir()
    assert list(drive.root.iterdir()) == []
    assert stat.S_IMODE(drive.root.stat().st_mode) == 0o770
    assert (drive.running, drive.closed) == (0, False)


def test_two_creates_make_two_folders(tmp_path):
    assert SessionDrive.create(tmp_path).root != SessionDrive.create(tmp_path).root
    assert len(list(tmp_path.iterdir())) == 2


@pytest.fixture
def drive(tmp_path) -> SessionDrive:
    base = tmp_path / "base"
    base.mkdir()
    return SessionDrive.create(base)


def test_a_path_is_inside_the_folder(drive):
    assert drive.resolve("/") == drive.root
    assert drive.resolve("/a/b.txt") == drive.root / "a" / "b.txt"
    assert drive.resolve("/a//./c/../b.txt") == drive.root / "a" / "b.txt"


def test_dot_dot_stays_inside(drive):
    assert drive.resolve("/../x") == drive.root / "x"
    assert drive.resolve("/../../..") == drive.root


@pytest.mark.parametrize("raw", ["a/b.txt", "", "/a\x00b", "/" + "a" * 4096])
def test_a_bad_path_is_refused(drive, raw):
    with pytest.raises(BadPath):
        drive.resolve(raw)


def test_a_link_on_the_way_is_refused(drive, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    (drive.root / "away").symlink_to(outside)

    with pytest.raises(BadPath):
        drive.resolve("/away/secret.txt")
    with pytest.raises(BadPath):
        drive.resolve("/away/new.txt")


def test_a_link_as_the_last_part_is_refused(drive, tmp_path):
    (drive.root / "a").mkdir()
    (drive.root / "a" / "link.txt").symlink_to(tmp_path / "anywhere.txt")

    with pytest.raises(BadPath):
        drive.resolve("/a/link.txt")


def test_a_path_that_does_not_exist_yet_resolves(drive):
    (drive.root / "a").mkdir()
    assert drive.resolve("/a/new/deeper.txt") == drive.root / "a" / "new" / "deeper.txt"


# Transfers.


async def test_a_fourth_transfer_at_once_is_too_many(drive):
    assert MAX_TRANSFERS == 3
    async with drive.transfer(), drive.transfer():
        assert drive.running == 2
        async with drive.transfer():
            assert drive.running == 3
            with pytest.raises(TooManyTransfers):
                async with drive.transfer():
                    pass
            assert drive.running == 3
    assert drive.running == 0


async def test_a_failed_transfer_frees_its_slot(drive):
    with pytest.raises(RuntimeError):
        async with drive.transfer():
            raise RuntimeError("broken")
    assert drive.running == 0


# Removal.


def test_remove_deletes_the_folder_and_what_was_written_in_it(drive):
    (drive.root / "a" / "b").mkdir(parents=True)
    (drive.root / "a" / "b" / "file.bin").write_bytes(b"x" * 100)
    (drive.root / "top.txt").write_text("hello")
    os.chmod(drive.root / "a" / "b", 0o500)

    drive.remove()

    assert not drive.root.exists() and drive.closed
    drive.remove()
    assert drive.closed


def test_a_part_swapped_for_a_link_is_placed_as_the_link_not_its_target(tmp_path):
    """The desktop may write links in its folder: a part it swapped for one must not hard-link what it points at."""
    outside = tmp_path / "outside.txt"
    outside.write_text("not the desktop's")
    folder = tmp_path / "drive"
    folder.mkdir()
    (folder / ".part").symlink_to(outside)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        _place(fd, ".part", "new.txt", replace=False)
    finally:
        os.close(fd)

    assert (folder / "new.txt").is_symlink()
    assert os.stat(outside).st_nlink == 1
    assert not (folder / ".part").exists(follow_symlinks=False)


def test_sweep_removes_every_leftover(tmp_path):
    for _ in range(2):
        (SessionDrive.create(tmp_path).root / "file.txt").write_text("left")
    (tmp_path / "stray.txt").write_text("stray")
    (tmp_path / "link").symlink_to(tmp_path / "nowhere")

    assert sweep_leftovers(tmp_path) == 4
    assert list(tmp_path.iterdir()) == []
    assert sweep_leftovers(tmp_path) == 0


def test_sweep_of_a_missing_base_removes_nothing(tmp_path):
    assert sweep_leftovers(tmp_path / "missing") == 0


async def test_the_lifespan_removes_leftovers(tmp_path):
    (SessionDrive.create(tmp_path).root / "file.txt").write_text("left")
    app = create_app(Settings(database_url=os.environ["DATABASE_URL"], notification_sender=False,
                              desktop_drive_dir=str(tmp_path)))

    async with app.router.lifespan_context(app):
        assert list(tmp_path.iterdir()) == []


async def test_a_failed_sweep_does_not_stop_the_start(tmp_path, monkeypatch, caplog):
    def broken(base: Path) -> int:
        raise PermissionError("the volume is read-only")

    monkeypatch.setattr("app.main.sweep_leftovers", broken)
    app = create_app(Settings(database_url=os.environ["DATABASE_URL"], notification_sender=False,
                              desktop_drive_dir=str(tmp_path)))
    async with app.router.lifespan_context(app):
        pass

    assert "leftover drive folders" in caplog.text


# The socket.


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
def guacd_params(monkeypatch) -> list[dict[str, str]]:
    """The parameters of every connection the backend opens through guacd."""
    seen: list[dict[str, str]] = []
    open_connection = guac.open_connection

    async def spied(protocol, params, size, **kwargs):
        seen.append(dict(params))
        return await open_connection(protocol, params, size, **kwargs)

    monkeypatch.setattr(guac, "open_connection", spied)
    return seen


def base() -> Path:
    return Path(get_settings().desktop_drive_dir)


def folders() -> set[Path]:
    return set(base().iterdir())


async def test_an_rdp_desktop_with_the_drive_has_its_folder_while_open(api, clock, socket_base, fake_desktop,
                                                                       guacd_params):
    before = folders()
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_drive=True))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "rdp")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            opened = await next_text(ws, timeout=40)
            assert opened["type"] == "opened" and opened["drive"] is True
            await frames_until(ws, "sync")
            drive = live.get(uuid.UUID(opened["session_id"])).drive
            assert drive is not None and drive.root.is_dir() and drive.root.parent == base()
            assert folders() - before == {drive.root}
            [params] = guacd_params
            assert (params["enable-drive"], params["drive-path"]) == ("true", str(drive.root))
            (drive.root / "written.txt").write_text("from the desktop")
    await eventually(lambda: not drive.root.exists())
    assert drive.closed and folders() == before


async def test_without_the_switch_no_folder_is_made(api, clock, socket_base, fake_desktop, guacd_params):
    before = folders()
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_drive=False))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "rdp")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            opened = await next_text(ws, timeout=40)
            assert opened["type"] == "opened" and opened["drive"] is False
            assert live.get(uuid.UUID(opened["session_id"])).drive is None
            assert folders() == before
    [params] = guacd_params
    assert params["enable-drive"] == "false"


async def test_a_vnc_desktop_has_no_drive_even_with_the_switch(api, clock, socket_base, fake_desktop, guacd_params):
    before = folders()
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_drive=True))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            opened = await next_text(ws, timeout=40)
            assert opened["type"] == "opened" and opened["drive"] is False
            assert folders() == before
    [params] = guacd_params
    assert "enable-drive" not in params


async def test_a_failed_attempt_leaves_no_folder(api, clock, socket_base, fake_desktop, guacd_params):
    before = folders()
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_drive=True))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "rdp")
        changed = await browser.patch(f"/api/servers/{server.id}/desktop-accounts/{account_id}",
                                      json={"password": "not-the-password-1"})
        assert changed.status_code == 200, changed.text
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            assert await next_text(ws, timeout=40) == {"type": "failed", "detail": "sign_in_refused"}
    [params] = guacd_params
    assert params["enable-drive"] == "true" and not Path(params["drive-path"]).exists()
    assert folders() == before


async def test_a_folder_that_cannot_be_made_fails_desktop_error(api, clock, socket_base, fake_desktop, guacd_params,
                                                               monkeypatch):
    monkeypatch.setattr(get_settings(), "desktop_drive_dir", str(base() / "missing" / "deeper"))
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_drive=True))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "rdp")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            assert await next_text(ws, timeout=40) == {"type": "failed", "detail": "desktop_error"}
    assert guacd_params == []

