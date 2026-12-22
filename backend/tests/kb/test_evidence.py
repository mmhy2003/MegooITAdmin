import pytest

from app.kb.evidence import EvidenceBlock, blocks, unclosed

# (name, body, [(label, text)]). The frontend's evidence test copies these cases, so both read a fence the same way.
CASES = [
    ("backtick fence with a label",
     "Before\n```evidence db-01 · journalctl -u nginx\nnginx: [emerg] bind() failed\nline two\n```\nAfter",
     [("db-01 · journalctl -u nginx", "nginx: [emerg] bind() failed\nline two")]),
    ("tilde fence",
     "~~~evidence web-02\nout\n~~~",
     [("web-02", "out")]),
    ("a longer backtick fence holds a line of three backticks",
     "````evidence x\n```\ninner\n```\n````",
     [("x", "```\ninner\n```")]),
    ("evidence without a label",
     "```evidence\nout\n```",
     [("", "out")]),
    ("a label's spaces are stripped",
     "```  evidence   a b  \nout\n```",
     [("a b", "out")]),
    ("evidences is not a block",
     "```evidences\nout\n```",
     []),
    ("Evidence is not a block",
     "```Evidence\nout\n```",
     []),
    ("an evidence fence inside another fence is not a block",
     "````md\n```evidence x\nout\n```\n````",
     []),
    ("an evidence fence after a closed other fence is a block",
     "```py\nprint(1)\n```\n```evidence x\nout\n```",
     [("x", "out")]),
    ("two blocks in one body",
     "```evidence a\none\n```\ntext\n~~~evidence b\ntwo\n~~~",
     [("a", "one"), ("b", "two")]),
    ("three spaces of indentation open and close a fence",
     "   ```evidence x\nout\n   ```",
     [("x", "out")]),
    ("four spaces of indentation are no fence",
     "    ```evidence x\nout\n    ```",
     []),
    ("a shorter closing fence does not close",
     "````evidence x\nout\n```\nmore\n````",
     [("x", "out\n```\nmore")]),
    ("a closing fence of the other character does not close",
     "```evidence x\nout\n~~~\n```",
     [("x", "out\n~~~")]),
    ("a closing fence followed by text does not close",
     "```evidence x\nout\n``` no\n```",
     [("x", "out\n``` no")]),
    ("a closing fence may be followed by spaces",
     "```evidence x\nout\n```   ",
     [("x", "out")]),
    ("a backtick fence whose info holds a backtick is no fence",
     "```evidence `x`\nout\n```",
     []),
    ("a tilde fence's info may hold a backtick",
     "~~~evidence `x`\nout\n~~~",
     [("`x`", "out")]),
    ("an empty block",
     "```evidence x\n```",
     [("x", "")]),
    ("two backticks are no fence",
     "``evidence x\nout\n``",
     []),
]


@pytest.mark.parametrize(("name", "body", "expected"), CASES, ids=[case[0] for case in CASES])
def test_the_evidence_blocks_of_a_body(name: str, body: str, expected: list[tuple[str, str]]) -> None:
    assert [(block.label, block.text) for block in blocks(body)] == expected


def test_a_block_knows_the_lines_of_its_fences() -> None:
    body = "intro\n\n```evidence x\na\nb\n```\nend"

    assert blocks(body) == [EvidenceBlock(label="x", text="a\nb", start_line=2, end_line=5)]


def test_an_unclosed_evidence_fence_is_no_block_and_is_unclosed() -> None:
    assert blocks("```evidence x\nline") == []
    assert unclosed("```evidence x\nline")


def test_an_unclosed_evidence_fence_after_a_closed_one_is_unclosed() -> None:
    assert unclosed("```evidence a\none\n```\n~~~evidence b\ntwo")


def test_an_unclosed_other_fence_is_not_unclosed() -> None:
    assert not unclosed("```py\nline")


def test_an_evidence_fence_inside_an_unclosed_other_fence_is_not_unclosed() -> None:
    assert not unclosed("````md\n```evidence x\nline")


def test_a_closed_body_is_not_unclosed() -> None:
    assert not unclosed("```evidence x\nline\n```")
    assert not unclosed("no fences at all")
