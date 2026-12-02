"""The bodies of a desktop's Shared drive panel."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

DriveKind = Literal["file", "folder", "link", "other"]


class DriveEntryOut(BaseModel):
    name: str
    # A link is listed, never followed.
    kind: DriveKind
    # A file's; None for anything else.
    size: int | None
    modified: datetime | None


class DriveFolderOut(BaseModel):
    path: str
    parent: str | None
    entries: list[DriveEntryOut]
    # The largest upload or download, in bytes.
    max_bytes: int


class DriveUploadOut(BaseModel):
    path: str
    size: int
    sha256: str
