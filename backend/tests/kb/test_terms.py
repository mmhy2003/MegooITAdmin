from app.kb.terms import EXCERPT, MAX_TERMS, excerpt, is_code, searchable, terms_of


def text_of(pieces):
    return "".join(piece.text for piece in pieces)


def marked(pieces):
    return [piece.text for piece in pieces if piece.match]


def test_punctuation_is_a_break():
    assert searchable("See /var/log/nginx/error.log, ORA-12541_x!") == "see var log nginx error log ora 12541 x"


def test_a_query_is_split_at_spaces_and_each_term_is_a_phrase():
    assert [(t.text, t.code) for t in terms_of("ORA-12541 listener ENOSPC Nginx")] == [
        ("ora 12541", True), ("listener", False), ("enospc", True), ("nginx", False),
    ]


def test_a_term_counts_once_and_only_punctuation_gives_none():
    assert [t.text for t in terms_of("disk Disk -- disk!")] == ["disk"]
    assert terms_of("-- ?! ...") == []


def test_at_most_32_terms():
    assert len(terms_of(" ".join(f"w{n}" for n in range(50)))) == MAX_TERMS == 32


def test_a_bare_number_is_no_code():
    assert {term.text: is_code(term) for term in terms_of("ORA-12541 ENOSPC 90 10.0.0.5 disk")} == {
        "ora 12541": True, "enospc": True, "90": False, "10 0 0 5": False, "disk": False,
    }


def test_words_of_other_scripts_are_kept():
    assert searchable("Диск заполнен 磁盘已满") == "диск заполнен 磁盘已满"


def test_an_excerpt_marks_each_match_near_the_most_terms():
    body = "disk " + "filler " * 100 + "The listener failed with ORA-12541 on the disk. " + "tail " * 100
    pieces = excerpt(body, terms_of("ora-12541 disk"))
    assert marked(pieces) == ["ORA-12541", "disk"]
    assert text_of(pieces).startswith("…") and text_of(pieces).endswith("…")
    assert len(text_of(pieces)) <= EXCERPT + 2


def test_a_phrase_over_a_line_break_is_marked_on_one_line():
    assert marked(excerpt("saw ORA\n12541 today", terms_of("ORA-12541"))) == ["ORA 12541"]


def test_without_a_match_the_excerpt_starts_at_start():
    body = "First part.\n\nSecond part."
    assert text_of(excerpt(body, terms_of("absent"), body.index("Second"))) == "…Second part."
    assert text_of(excerpt("Short.", [])) == "Short."
