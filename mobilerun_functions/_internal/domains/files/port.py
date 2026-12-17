"""`ctx.files` and `ctx.artifacts`: Files a run creates and the artifacts that point at them.

A File is a stored object; creating one does not make it an artifact. An artifact is the run's
reference to a File; the platform sets its kind from the File. Hosted runs reach the platform;
every other run uses the local sinks below, which record in memory (and optionally write a
folder) and never invent ids that look like platform ids.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from ...runtime.run.payload import UploadData


class _ApiModel(BaseModel):
    """Field names in snake_case, accepted and dumped (`by_alias=True`) in the API's camelCase."""

    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, frozen=True, extra="ignore"
    )


class File(_ApiModel):
    """A stored file, as the platform describes it."""

    id: str
    filename: str
    mime_type: str
    size_bytes: int
    purpose: str | None = None
    md5: str | None = None
    status: str | None = None
    source: str | None = None
    billed: bool | None = None
    created_at: datetime | None = None
    expires_at: datetime | None = None
    url: str | None = None


class ArtifactRef(_ApiModel):
    """The run's reference to a File; `kind` is the kind the platform answered for that File."""

    file_id: str
    kind: str


def file_id_of(file: File | str) -> str:
    """The id of a File or of its id string."""
    if isinstance(file, File):
        return file.id
    if isinstance(file, str):
        return file
    raise TypeError("file must be a File or a file id")


class RunFiles(Protocol):
    async def upload(
        self,
        name: str,
        mime_type: str,
        data: UploadData,
        *,
        idempotency_key: str | None = None,
    ) -> File:
        """Store `data` as a new File of the run.

        `data` is bytes or a seekable binary file. A call with the same `idempotency_key` and
        the same details returns the same File in hosted runs; without a key every call makes
        a new File. Local sinks record every call, including repeated idempotency keys.
        Raises `RunOutputError` subclasses for refusals and `FileUploadError` when the bytes
        could not be stored.
        """
        ...


class RunArtifacts(Protocol):
    async def add(self, file: File | str) -> ArtifactRef:
        """Register an existing File (or its id) as an artifact of the run.

        The platform sets the kind from the File; the caller does not name it. Adding the same File
        again returns the same artifact. The File itself is never
        changed. Raises `RunOutputError` subclasses for refusals.
        """
        ...
