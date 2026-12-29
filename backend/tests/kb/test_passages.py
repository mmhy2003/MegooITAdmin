import pytest

from app.kb.passages import PASSAGE, split

PARAGRAPHS = "\n\n".join(letter * 500 for letter in "abc")
HEADINGS = "# Cause\n" + "a " * 150 + "\n# Fix\n" + "b " * 150
SHORT_SECTIONS = "# A\nx\n# B\ny"
LONG_PARAGRAPH = "\n".join(f"{n:02} " + "x" * 97 for n in range(40))
LONG_LINE = "".join(chr(ord("a") + n % 26) for n in range(5000))
NON_LATIN = "磁盘" * 1500
BLANK = "   \n"


def passages_of(body):
    return [body[start:end] for start, end in split(body)]


def test_paragraphs_share_a_passage_while_they_fit():
    assert passages_of(PARAGRAPHS) == ["a" * 500 + "\n\n" + "b" * 500, "c" * 500]


def test_a_heading_starts_a_passage():
    cause, fix = passages_of(HEADINGS)
    assert cause.startswith("# Cause")
    assert fix.startswith("# Fix")


def test_short_sections_stay_together():
    assert passages_of(SHORT_SECTIONS) == [SHORT_SECTIONS]


def test_a_long_paragraph_is_cut_at_line_ends():
    passages = passages_of(LONG_PARAGRAPH)
    assert len(passages) > 1
    assert all(len(passage) <= PASSAGE for passage in passages)
    assert "\n".join(passages) == LONG_PARAGRAPH


def test_a_line_without_a_space_is_cut_at_the_limit():
    passages = passages_of(LONG_LINE)
    assert len(passages) == 5
    assert all(len(passage) <= PASSAGE for passage in passages)
    assert "".join(passages) == LONG_LINE


def test_text_without_spaces_between_words_is_split_whole():
    passages = passages_of(NON_LATIN)
    assert all(len(passage) <= PASSAGE for passage in passages)
    assert "".join(passages) == NON_LATIN


def test_a_blank_or_short_body_is_one_passage():
    assert split(BLANK) == [(0, 4)]
    assert split("Text.") == [(0, 5)]


@pytest.mark.parametrize(
    "body",
    [PARAGRAPHS, HEADINGS, SHORT_SECTIONS, LONG_PARAGRAPH, LONG_LINE, NON_LATIN, BLANK, "Text."],
    ids=["paragraphs", "headings", "short sections", "long paragraph", "long line", "non-Latin", "blank", "short"],
)
def test_passages_are_in_order_and_leave_out_only_whitespace(body):
    at = 0
    for start, end in split(body):
        assert at <= start < end
        assert not body[at:start].strip()
        at = end
    assert not body[at:].strip()
