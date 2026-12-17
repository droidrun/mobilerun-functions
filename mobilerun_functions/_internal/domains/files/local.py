from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ...runtime.run.payload import Payload, UploadData
from .port import ArtifactRef, File, file_id_of

LOCAL_ID_PREFIX = "local-"


class RecordedUpload(BaseModel):
    """One call of `LocalFiles.upload`."""

    model_config = ConfigDict(frozen=True)

    file: File
    data: bytes
    path: Path | None = None


class LocalFiles:
    """`ctx.files` outside a hosted run: records uploads; `directory` also gets the bytes."""

    def __init__(self, directory: str | Path | None = None) -> None:
        self._directory = Path(directory) if directory is not None else None
        self.uploads: list[RecordedUpload] = []

    async def upload(
        self,
        name: str,
        mime_type: str,
        data: UploadData,
        *,
        idempotency_key: str | None = None,
    ) -> File:
        content = Payload(data).read_all()
        file_id = f"{LOCAL_ID_PREFIX}{len(self.uploads) + 1}"
        file = File(id=file_id, filename=name, mime_type=mime_type, size_bytes=len(content))
        path = self._write(file_id, name, content)
        self.uploads.append(RecordedUpload(file=file, data=content, path=path))
        return file

    def _write(self, file_id: str, name: str, content: bytes) -> Path | None:
        if self._directory is None:
            return None
        path = self._directory / f"{file_id}-{Path(name).name or 'file'}"
        path.write_bytes(content)
        return path


class LocalArtifacts:
    """`ctx.artifacts` outside a hosted run: records the references a script adds."""

    def __init__(self) -> None:
        self.added: list[ArtifactRef] = []

    async def add(self, file: File | str) -> ArtifactRef:
        # Local stand-in: no platform answers a kind, and a Function's own File is a run output.
        ref = ArtifactRef(file_id=file_id_of(file), kind="output")
        if ref not in self.added:
            self.added.append(ref)
        return ref
