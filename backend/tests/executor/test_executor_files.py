"""A file write's text (MITA-47): one canonical JSON object, parsed strictly, and its edits applied to a file's text
only where each old text stands exactly once. Pure: no server."""

import json

import pytest

from app.executor.files import BadFileWrite, FileWrite, FileWriteError, apply, canonical, diff, parse


def _dump(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_canonical_edits_round_trip():
    text = canonical("/etc/app.conf", False, edits=[("port = 80", "port = 8080"), ("é", "ü")])

    assert text == (
        '{"as_root":false,"edits":[{"new":"port = 8080","old":"port = 80"},{"new":"ü","old":"é"}],'
        '"path":"/etc/app.conf"}'
    )
    assert parse(text) == FileWrite(
        path="/etc/app.conf", as_root=False, edits=(("port = 80", "port = 8080"), ("é", "ü")), content=None
    )


def test_canonical_content_round_trips():
    text = canonical("/srv/new.txt", True, content="hello\n")

    assert text == '{"as_root":true,"content":"hello\\n","path":"/srv/new.txt"}'
    assert parse(text) == FileWrite(path="/srv/new.txt", as_root=True, edits=None, content="hello\n")


def test_canonical_needs_edits_or_content_but_not_both():
    with pytest.raises(ValueError):
        canonical("/a", False)
    with pytest.raises(ValueError):
        canonical("/a", False, edits=[("x", "y")], content="z")


@pytest.mark.parametrize(
    "text",
    [
        # Not the canonical form: key order, spaces, ASCII escapes.
        '{"path":"/a","as_root":false,"edits":[{"new":"y","old":"x"}]}',
        '{"as_root": false, "edits": [{"new": "y", "old": "x"}], "path": "/a"}',
        '{"as_root":false,"edits":[{"new":"\\u00e9","old":"x"}],"path":"/a"}',
        # Not a path the executor takes.
        _dump({"as_root": False, "edits": [{"new": "y", "old": "x"}], "path": "etc/a"}),
        _dump({"as_root": False, "edits": [{"new": "y", "old": "x"}], "path": "/etc/../a"}),
        _dump({"as_root": False, "edits": [{"new": "y", "old": "x"}], "path": "/etc//a"}),
        # A path with a control character: a newline could end a status line early.
        _dump({"as_root": False, "content": "z", "path": "/etc/sudoers.d/x new\nfoo"}),
        _dump({"as_root": False, "content": "z", "path": "/etc/a\tb"}),
        _dump({"as_root": False, "content": "z", "path": "/etc/a\x7f"}),
        # Edits that say nothing.
        _dump({"as_root": False, "edits": [{"new": "y", "old": ""}], "path": "/a"}),
        _dump({"as_root": False, "edits": [{"new": "x", "old": "x"}], "path": "/a"}),
        _dump({"as_root": False, "edits": [], "path": "/a"}),
        _dump({"as_root": False, "edits": [{"new": str(i), "old": f"x{i}"} for i in range(21)], "path": "/a"}),
        # Both, neither, or something else.
        _dump({"as_root": False, "content": "z", "edits": [{"new": "y", "old": "x"}], "path": "/a"}),
        _dump({"as_root": False, "path": "/a"}),
        _dump({"as_root": False, "edits": [{"new": "y", "old": "x", "why": "z"}], "path": "/a"}),
        _dump({"as_root": 0, "edits": [{"new": "y", "old": "x"}], "path": "/a"}),
        _dump({"as_root": False, "content": 5, "path": "/a"}),
        _dump({"as_root": False, "content": "a\x00b", "path": "/a"}),
        _dump(["/a"]),
        "not json",
    ],
)
def test_parse_refuses_anything_but_the_canonical_form(text):
    with pytest.raises(BadFileWrite):
        parse(text)


def test_parse_takes_twenty_edits():
    edits = [(f"x{i}", str(i)) for i in range(20)]

    assert parse(canonical("/a", False, edits=edits)).edits == tuple(edits)


def test_apply_replaces_each_old_text_in_order():
    text = "a = 1\nb = 2\n"

    # The second edit sees the first one's result.
    assert apply(text, (("a = 1", "a = 10"), ("a = 10\n", "a = 11\n"), ("b", "c"))) == "a = 11\nc = 2\n"


def test_apply_refuses_an_old_text_that_is_not_there():
    with pytest.raises(FileWriteError) as refused:
        apply("a = 1\n", (("b = 2", "b = 3"),))

    assert refused.value.reason == "edit_not_found"


@pytest.mark.parametrize("text", ["x = 1\nx = 1\n", "aaa"])
def test_apply_refuses_an_old_text_that_stands_twice(text):
    old = "x = 1" if text.startswith("x") else "aa"  # "aa" stands twice in "aaa", overlapping

    with pytest.raises(FileWriteError) as refused:
        apply(text, ((old, "y"),))

    assert refused.value.reason == "edit_ambiguous"


def test_the_diff_splits_lines_on_newlines_only():
    old = "a\x0cb\r\nc = 1\x85\u2028\n"
    new = old.replace("1", "2")

    assert diff("/f", old, new, "o", "n").decode() == (
        "--- a/f\tsha256:o\n"
        "+++ b/f\tsha256:n\n"
        "@@ -1,2 +1,2 @@\n"
        " a\x0cb\r\n"
        "-c = 1\x85\u2028\n"
        "+c = 2\x85\u2028\n"
    )
