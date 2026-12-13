"""Evidence a person attaches to a message: text selected in their own terminal, or log lines of a server whose logs
they may view. Each piece is checked against the limits and the person's rights, redacted by the vault door from the
secrets allowed on its server, then masked where the secret scan still finds secret-like text. Nothing here logs a
piece's text."""

from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import NOT_FOUND
from app.access.permissions import Access, Permission
from app.agents import prompt
from app.agents.schemas import EvidenceIn, TerminalEvidenceIn
from app.auth.models import User
from app.inventory.models import Server
from app.remote.models import RemoteSession
from app.vault import secret_scan
from app.vault.crypto import VaultError
from app.vault.door import OpeningNotFound, door

MAX_LINES = 200
MAX_BYTES = 64 * 1024


@dataclass(frozen=True)
class Piece:
    kind: str  # "terminal" | "logs"
    server_id: UUID
    server: str
    label: str  # logs: the browser's label; terminal: f"Terminal as {account}"
    text: str


def lines_of(text: str) -> int:
    return len(text.splitlines())


def _fits(text: str) -> bool:
    return len(text.encode()) <= MAX_BYTES and lines_of(text) <= MAX_LINES


async def _terminal(db: AsyncSession, user: User, piece: TerminalEvidenceIn) -> Piece:
    remote = await db.get(RemoteSession, piece.remote_session_id)
    if remote is None or remote.user_id != user.id or remote.protocol != "ssh" or remote.server_id is None:
        raise HTTPException(404, NOT_FOUND)
    server = await db.get(Server, remote.server_id)
    if server is None:
        raise HTTPException(404, NOT_FOUND)
    return Piece("terminal", server.id, server.name, f"Terminal as {remote.account}", piece.text)


async def resolve(db: AsyncSession, user: User, access: Access, pieces: list[EvidenceIn]) -> list[Piece]:
    """422 too_large for a text over MAX_BYTES (UTF-8) or MAX_LINES. 404 not_found for a terminal session that is not
    the person's own SSH session or whose server is gone, and for a server that does not exist or whose logs the
    person may not view."""
    if not all(_fits(piece.text) for piece in pieces):
        raise HTTPException(422, "too_large")
    resolved = []
    for piece in pieces:
        if isinstance(piece, TerminalEvidenceIn):
            resolved.append(await _terminal(db, user, piece))
            continue
        server = await db.get(Server, piece.server_id)
        if server is None or not access.allows(Permission.VIEW_LOGS, server.server_group_id):
            raise HTTPException(404, NOT_FOUND)
        resolved.append(Piece("logs", server.id, server.name, piece.label, piece.text))
    return resolved


async def redact(pieces: list[Piece]) -> tuple[list[dict], list[dict]]:
    """The pieces to store and the event's pieces. One door redaction per server, in the pieces' order: any failure
    of the door is 503 redaction_unavailable, and a server gone meanwhile 404 not_found."""
    by_server: dict[UUID, list[int]] = {}
    for index, piece in enumerate(pieces):
        by_server.setdefault(piece.server_id, []).append(index)
    redacted: dict[int, tuple[str, int]] = {}
    for server_id, indexes in by_server.items():
        try:
            texts, markers = await door().redact(server_id, [pieces[i].text for i in indexes])
        except OpeningNotFound:
            raise HTTPException(404, NOT_FOUND) from None
        except VaultError:
            raise HTTPException(503, "redaction_unavailable") from None
        redacted.update(zip(indexes, zip(texts, markers, strict=True), strict=True))
    stored, events = [], []
    for index, piece in enumerate(pieces):
        text, markers = redacted[index]
        masked_text, masked = secret_scan.mask(text)
        lines = lines_of(piece.text)
        stored.append(
            {
                "kind": piece.kind,
                "server_id": str(piece.server_id),
                "server": piece.server,
                "label": piece.label,
                "text": masked_text,
                "lines": lines,
                "redacted": markers,
                "masked": masked,
                "nonce": prompt.new_nonce(),
            }
        )
        events.append(
            {
                "kind": piece.kind,
                "server_id": str(piece.server_id),
                "server": piece.server,
                "bytes": len(piece.text.encode()),
                "lines": lines,
                "markers": markers,
                "masked": masked,
            }
        )
    return stored, events
