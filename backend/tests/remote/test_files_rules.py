import pytest

from app.remote.files import BadPath, clean_path, name_of, parent_of, part_path, text_of


def test_clean_path_normalizes_dots_and_slashes():
    assert clean_path("/home/ops/../ops/./a") == "/home/ops/a"
    assert clean_path("//etc") == "/etc"
    assert clean_path("/a/") == "/a"
    assert clean_path("/..") == "/"


def test_clean_path_refuses_a_relative_path_a_nul_and_4097_bytes():
    assert clean_path("/" + "a" * 4095) == "/" + "a" * 4095
    for raw in ("home/ops", "", "/a\x00b", "/" + "a" * 4096, "/" + "é" * 2048):
        with pytest.raises(BadPath):
            clean_path(raw)


def test_name_and_parent():
    assert name_of("/") == ""
    assert parent_of("/") is None
    assert name_of("/a/b") == "b"
    assert parent_of("/a/b") == "/a"
    assert name_of("/a") == "a"
    assert parent_of("/a") == "/"


def test_part_path_sits_beside_the_target():
    assert part_path("/a/b.txt", "0a1b2c3d") == "/a/.b.txt.0a1b2c3d.megoo-part"
    assert part_path("/b.txt", "0a1b2c3d") == "/.b.txt.0a1b2c3d.megoo-part"
    assert part_path("/a/" + "n" * 255, "0a1b2c3d") == "/a/." + "n" * 200 + ".0a1b2c3d.megoo-part"


def test_text_of():
    assert text_of(b"a\nb") == "a\nb"
    assert text_of(b"a\r\nb\r\n") == "a\r\nb\r\n"
    assert text_of(b"a\r\nb\n") is None
    assert text_of(b"\xff") is None
    assert text_of(b"a\x00") is None
    assert text_of(b"") == ""
    # A textarea turns a lone "\r" into a line break of its own kind, so saving would change it.
    assert text_of(b"a\rb") is None
    assert text_of(b"a\r\nb\r") is None
