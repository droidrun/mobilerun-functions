"""Attach hosted run files as artifacts."""

import asyncio
import mimetypes
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import httpx
import mobilerun_sdk
from mobilerun.utils.network.quiet import quiet_transport_logs  # type: ignore[import-untyped]

from mobilerun_functions.config.settings import MAX_FILE_SIZE_BYTES
from mobilerun_functions.errors import FileUploadError, FunctionsError
from mobilerun_functions.function.models.file import File


class HostedFiles:
    """Upload and attach files using the run credential."""

    def __init__(self, run_id: str | None, api_key: str | None, base_url: str | None) -> None:
        self._run_id = run_id
        self._api_key = api_key
        self._base_url = base_url

    async def upload(self, name: str, data: bytes | Path, *, mime_type: str | None = None) -> File:
        if self._run_id is None:
            raise FunctionsError("ctx.files works only in cloud runs")
        if not self._api_key or not self._base_url:
            raise FileUploadError("File upload failed")
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            raise FileUploadError("Invalid file name")
        try:
            if isinstance(data, Path):

                def read_file() -> bytes:
                    if data.stat().st_size > MAX_FILE_SIZE_BYTES:
                        raise FileUploadError("File size exceeds 50 MiB")
                    with data.open("rb") as file:
                        return file.read(MAX_FILE_SIZE_BYTES + 1)

                content = await asyncio.to_thread(read_file)
            else:
                content = bytes(data)
        except (OSError, TypeError, ValueError):
            raise FileUploadError("File upload failed") from None
        if len(content) > MAX_FILE_SIZE_BYTES:
            raise FileUploadError("File size exceeds 50 MiB")
        mime = mime_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        path = f"/compute/runs/{quote(self._run_id, safe='')}/files"
        try:
            with quiet_transport_logs("mobilerun_sdk._base_client"):
                async with mobilerun_sdk.AsyncMobilerun(
                    api_key=self._api_key, base_url=self._base_url
                ) as client:
                    created = await client.post(
                        path,
                        cast_to=dict,
                        body={"filename": name, "mimeType": mime, "sizeBytes": len(content)},
                        options={"headers": {"Idempotency-Key": str(uuid4())}},
                    )
                    file_id = created["data"]["file"]["id"]
                    upload = created["data"]["upload"]
                    if upload is not None:
                        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as http:
                            response = await http.put(
                                upload["url"], headers=upload["headers"], content=content
                            )
                            response.raise_for_status()
                    await client.post(
                        f"{path}/{quote(file_id, safe='')}/confirm",
                        cast_to=dict,
                    )
                    await client.post(
                        f"/compute/runs/{quote(self._run_id, safe='')}/artifacts",
                        cast_to=dict,
                        body={"fileId": file_id},
                    )
        except Exception:
            raise FileUploadError("File upload failed") from None
        return File(id=file_id, name=name, mime_type=mime, size_bytes=len(content))
