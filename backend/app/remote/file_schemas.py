"""The bodies of a terminal's file routes."""

from datetime import datetime

from pydantic import BaseModel, Field

from app.remote.files import TEXT_MAX
from app.ssh.client import FileKind


class EntryOut(BaseModel):
    name: str  # decoded with "replace" when broken_name
    kind: FileKind
    size: int | None
    modified: datetime | None
    mode: int | None
    link_target: str | None
    # What a link leads to; None for anything else, or a link that leads nowhere.
    target_kind: FileKind | None
    # The name is not UTF-8: it is listed, without actions.
    broken_name: bool


class FolderOut(BaseModel):
    path: str
    parent: str | None
    entries: list[EntryOut]
    truncated: bool
    # The largest upload or download, in bytes.
    max_bytes: int


class DownloadCheckOut(BaseModel):
    path: str
    name: str
    size: int


class TextFileOut(BaseModel):
    path: str
    content: str
    size: int
    sha256: str
    modified: datetime | None


class UploadOut(BaseModel):
    path: str
    size: int
    sha256: str


class TextSaveIn(BaseModel):
    path: str
    # In characters; the route refuses more than TEXT_MAX bytes once encoded.
    content: str = Field(max_length=TEXT_MAX)
    # The file's hash when the editor opened it.
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Save even though the file changed on the server since.
    overwrite: bool = False


class TextSavedOut(BaseModel):
    path: str
    size: int
    sha256: str
    modified: datetime | None


class RenameIn(BaseModel):
    path: str
    new_path: str


class RenamedOut(BaseModel):
    path: str
    new_path: str


class DeleteIn(BaseModel):
    path: str


class DeletedOut(BaseModel):
    path: str
