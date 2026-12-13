import pytest

from app.vault.secret_scan import KINDS, Finding, mask, scan

PEM_BODY = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\nQyNTUxOQAAACD"
PEM = f"-----BEGIN OPENSSH PRIVATE KEY-----\n{PEM_BODY}\n-----END OPENSSH PRIVATE KEY-----"
GITHUB = "ghp_" + "a1B2c3D4e5" * 3 + "F6g7H8"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"

TOKENS = [
    "AKIAIOSFODNN7EXAMPLE",
    GITHUB,
    "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz",
    "glpat-xYz12345678901234567",
    "xoxb-123456789012-abcdefghij",
    "sk_live_4eC39HqLyjWDarjtT1zdp7dc",
    "sk-proj-abcdefghij0123456789KLMN",
    "AIzaSyA1234567890abcdefghijklmnopqrstuv",
    "npm_" + "abcdefghij" * 3 + "ABCDEF",
    JWT,
]


def one(text: str) -> Finding:
    findings = scan(text)
    assert len(findings) == 1, findings
    return findings[0]


def span(text: str, part: str) -> tuple[int, int]:
    start = text.index(part)
    return start, start + len(part)


def test_kinds_are_the_five_rules():
    assert KINDS == ("private_key", "token", "assignment", "url_password", "auth_header")


def test_a_private_key_block_spans_the_whole_block():
    text = f"here it is:\n{PEM}\nthanks"
    assert one(text) == Finding("private_key", *span(text, PEM))


def test_a_private_key_with_no_end_line_spans_to_the_end_of_the_text():
    head = f"-----BEGIN OPENSSH PRIVATE KEY-----\n{PEM_BODY}"
    text = f"pasted: {head}"
    assert one(text) == Finding("private_key", text.index("-----"), len(text))


@pytest.mark.parametrize("token", TOKENS)
def test_a_token_spans_the_whole_token(token):
    text = f"I use {token} for it"
    assert one(text) == Finding("token", *span(text, token))


def test_an_assignment_spans_the_value_only():
    text = "the password=hunter2hunter2 for web-1"
    assert one(text) == Finding("assignment", 13, 27)


def test_a_quoted_json_assignment_spans_the_value_only():
    text = '{"api_key": "abcd1234efgh"}'
    assert one(text) == Finding("assignment", *span(text, "abcd1234efgh"))


def test_a_url_password_spans_the_password_only():
    text = "connect to postgres://app:S3cretPass@db:5432/x now"
    assert one(text) == Finding("url_password", *span(text, "S3cretPass"))


def test_an_auth_header_spans_the_credential_only():
    text = "Authorization: Bearer abcdefgh12345678"
    assert one(text) == Finding("auth_header", *span(text, "abcdefgh12345678"))


@pytest.mark.parametrize(
    "text",
    [
        "password=$DB_PASSWORD",
        "password=${db-password}",
        "password=[REDACTED:DB]",
        "password=[SECRET-LIKE]",
        "password=<your password>",
        "password=********",
        "password=changeme",
        "token: short",
        "git checkout 3f786850e387550fdab836ed7e6dc881de23001b",
        "server 123e4567-e89b-12d3-a456-426614174000 is down",
        "sha256 e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "use a Bearer token to call it",
    ],
)
def test_no_finding_for_references_placeholders_and_ordinary_text(text):
    assert scan(text) == []


def test_an_emoji_before_a_finding_shifts_its_start_by_two_as_javascript_counts():
    plain = scan("password=hunter2hunter2")[0]
    shifted = scan("🔥password=hunter2hunter2")[0]
    assert (shifted.start, shifted.end) == (plain.start + 2, plain.end + 2)


def test_a_token_inside_an_assignment_gives_one_finding_the_outer_one():
    text = f'password="abc:{GITHUB}"'
    assert one(text) == Finding("assignment", *span(text, f"abc:{GITHUB}"))


def test_findings_are_sorted_by_start():
    text = f"Authorization: Bearer abcdefgh12345678 and {GITHUB}"
    assert [finding.kind for finding in scan(text)] == ["auth_header", "token"]


def test_mask_replaces_each_finding_and_counts_them():
    text = f"🔥password=hunter2hunter2 and {GITHUB}!"
    assert mask(text) == ("🔥password=[SECRET-LIKE] and [SECRET-LIKE]!", 2)


def test_mask_leaves_text_without_findings_unchanged():
    text = "password=$DB_PASSWORD on 🔥 web-1"
    assert mask(text) == (text, 0)
