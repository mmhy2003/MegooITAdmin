"""The secret scan: it finds secret-like text in a message a person writes to an agent (PRD §8.6).

It knows the shapes of secrets, not their values: a private key block, a token with a known prefix, a value assigned to
a secret-like name, the password of a URL and the credential of an Authorization header. A reference to a secret
($NAME, ${NAME}), a redaction marker or a placeholder is no finding. There is no randomness rule, so a commit ID, a UUID
or a hash is no finding either.

Pure: no I/O, no logging. Offsets are in UTF-16 code units, as JavaScript counts a string, so a browser can mark
them."""

import re
from dataclasses import dataclass

KINDS = ("private_key", "token", "assignment", "url_password", "auth_header")
MARKER = "[SECRET-LIKE]"


@dataclass(frozen=True)
class Finding:
    kind: str
    start: int  # in UTF-16 code units, as JavaScript counts a string
    end: int


_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----.*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|\Z)", re.S)
_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"(?:AKIA|ASIA)[0-9A-Z]{16}"                       # AWS access key ID
    r"|gh[pousr]_[A-Za-z0-9]{36,255}"                  # GitHub
    r"|github_pat_[A-Za-z0-9_]{22,255}"
    r"|glpat-[A-Za-z0-9_-]{20,}"                       # GitLab
    r"|xox[abposr]-[A-Za-z0-9-]{10,}"                  # Slack
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"       # Stripe
    r"|sk-[A-Za-z0-9_-]{20,}"                          # OpenAI-style and Anthropic keys
    r"|AIza[0-9A-Za-z_-]{35}"                          # Google
    r"|npm_[A-Za-z0-9]{36}"                            # npm
    r"|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"  # a JWT
    r")")
_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z0-9])[A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key"
    r"|private[_-]?key)[A-Za-z0-9_.-]*[\"']?\s*[:=]\s*[\"']?(?P<value>[^\s\"']{8,})")
_URL_PASSWORD = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]+:(?P<value>[^\s/@]+)@")
_AUTH_HEADER = re.compile(r"(?i)\b(?:Bearer|Basic)\s+(?P<value>[A-Za-z0-9._~+/=-]{8,})")
_NOT_A_VALUE = re.compile(
    r"\$[A-Za-z_][A-Za-z0-9_]*|\$\{[A-Za-z0-9_.-]{1,64}\}"     # a reference
    r"|\[REDACTED:[A-Za-z0-9_.-]{1,64}\](?:\[REDACTED:[A-Za-z0-9_.-]{1,64}\])*|\[SECRET-LIKE\]"  # a marker
    r"|<[^<>]*>|\{\{.*\}\}|\*+|x{3,}|X{3,}|\.{3,}|•+"         # a placeholder
    r"|(?i:changeme|password|secret|example|redacted|hidden|none|null)")

_WHOLE = (("private_key", _PRIVATE_KEY), ("token", _TOKEN))
_VALUE = (("assignment", _ASSIGNMENT), ("url_password", _URL_PASSWORD), ("auth_header", _AUTH_HEADER))


def _spans(text: str) -> list[tuple[str, int, int]]:
    """The findings by Python indexes, sorted by start, with every finding that lies inside another dropped."""
    found = [(kind, m.start(), m.end()) for kind, pattern in _WHOLE for m in pattern.finditer(text)]
    for kind, pattern in _VALUE:
        for m in pattern.finditer(text):
            if not _NOT_A_VALUE.fullmatch(m.group("value").rstrip(",;)")):
                found.append((kind, m.start("value"), m.end("value")))
    # The outer one first at each start; of two equal spans the earlier kind stays.
    found.sort(key=lambda f: (f[1], -f[2], KINDS.index(f[0])))
    kept: list[tuple[str, int, int]] = []
    for kind, start, end in found:
        if kept and end <= kept[-1][2]:
            continue
        kept.append((kind, start, end))
    return kept


def scan(text: str) -> list[Finding]:
    """The secret-like parts of a text, sorted by start, with offsets in UTF-16 code units."""
    spans = _spans(text)
    units: dict[int, int] = {}
    at = 0
    wide = 0  # characters before `at` that take two UTF-16 units
    for i in sorted({i for _, start, end in spans for i in (start, end)}):
        wide += sum(1 for c in text[at:i] if ord(c) > 0xFFFF)
        at = i
        units[i] = i + wide
    return [Finding(kind, units[start], units[end]) for kind, start, end in spans]


def mask(text: str) -> tuple[str, int]:
    """The text with each finding replaced by [SECRET-LIKE], and how many it replaced."""
    spans = _spans(text)
    parts = []
    at = 0
    for _, start, end in spans:
        parts.append(text[at:start])
        parts.append(MARKER)
        at = end
    parts.append(text[at:])
    return "".join(parts), len(spans)
