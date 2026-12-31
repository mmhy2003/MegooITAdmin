"""The redaction of an entry's write (PRD §11.4): one vault door call replaces the values of the entry's group's
secrets (every secret of the vault for a platform entry) by their markers, then the secret scan looks for secret-like
text. A person's save with findings is refused with the places in the redacted texts; an agent's is masked.

mask_texts() does the same to texts the platform kept as they were, before the knowledge base shows or stores them.

Nothing here logs a title, a body, a tag or such a text."""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException

from app.kb.schemas import MAX_BODY, MAX_TITLE
from app.vault import secret_scan
from app.vault.crypto import VaultError
from app.vault.door import door

MARKER = re.compile(r"\[REDACTED:([A-Za-z0-9_.-]+)\]")
TEXTS_PER_CALL = 5  # the vault door's limit
BETWEEN = "\x00"  # joins texts for the vault door: no text and no secret holds one


@dataclass(frozen=True)
class Place:
    field: str  # "title" | "body"
    kind: str
    start: int  # in UTF-16 code units of the redacted text
    end: int


class SecretLike(Exception):
    """A person's save holds secret-like text: the redacted title and body, and where each finding is in them."""

    def __init__(self, title: str, body: str, places: list[Place]) -> None:
        super().__init__("secret_like")
        self.title = title
        self.body = body
        self.places = places


@dataclass(frozen=True)
class Cleaned:
    title: str
    body: str
    tags: list[str]
    redacted: int  # markers the door wrote (title + body)
    masked: int  # [SECRET-LIKE] written (agent only)
    markers: list[str]  # sorted names of [REDACTED:NAME] the save wrote


async def clean(group_id: UUID | None, title: str, body: str, tags: list[str], *, mask: bool) -> Cleaned:
    """The write redacted against the group's secrets, or the whole vault's when group_id is None, then scanned. With
    mask=False secret-like text raises SecretLike; with mask=True it is replaced by [SECRET-LIKE]."""
    sent = [title, body, "\n".join(tags)]
    try:
        if group_id is None:
            texts, counts = await door().redact_vault(sent)
        else:
            texts, counts = await door().redact_group(group_id, sent)
    except VaultError:
        raise HTTPException(503, "redaction_unavailable") from None
    new_title, new_body, new_tags = texts
    if new_tags != sent[2] or secret_scan.scan(new_tags):
        raise HTTPException(422, "secret_in_tags")

    places = [
        Place(field, finding.kind, finding.start, finding.end)
        for field, value in (("title", new_title), ("body", new_body))
        for finding in secret_scan.scan(value)
    ]
    masked = 0
    if places:
        if not mask:
            raise SecretLike(new_title, new_body, places)
        new_title, in_title = secret_scan.mask(new_title)
        new_body, in_body = secret_scan.mask(new_body)
        masked = in_title + in_body
    # A marker can be longer than the value it replaces: the stored text must still be one the next edit can send.
    if len(new_title) > MAX_TITLE or len(new_body) > MAX_BODY:
        raise HTTPException(422, "too_long")

    written = Counter(MARKER.findall(texts[0] + "\n" + texts[1])) - Counter(MARKER.findall(title + "\n" + body))
    return Cleaned(new_title, new_body, list(tags), counts[0] + counts[1], masked, sorted(written))


async def mask_texts(group_id: UUID | None, texts: Sequence[str]) -> list[str]:
    """The texts, whole, without the values of the group's secrets (every secret of the vault when group_id is None)
    and with their secret-like text masked. Several go to the vault door as one, as a call of it opens every secret and
    takes few texts. VaultError when the door does not answer."""
    packs: list[str] = []
    for text in texts:
        if packs and len(packs[-1]) + len(BETWEEN) + len(text) <= MAX_BODY:
            packs[-1] += BETWEEN + text
        else:
            packs.append(text)
    redacted: list[str] = []
    for start in range(0, len(packs), TEXTS_PER_CALL):
        sent = packs[start : start + TEXTS_PER_CALL]
        if group_id is None:
            answers, _ = await door().redact_vault(sent)
        else:
            answers, _ = await door().redact_group(group_id, sent)
        redacted += [text for answer in answers for text in answer.split(BETWEEN)]
    return [secret_scan.mask(text)[0] for text in redacted]
