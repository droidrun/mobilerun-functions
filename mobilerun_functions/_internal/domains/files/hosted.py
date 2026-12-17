"""Files and artifacts of a hosted run: its own routes, and the signed upload of the bytes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from ...runtime.api.errors import FileUploadError, RunOutputError
from ...runtime.common import api_path
from ...runtime.run.connection import Connection
from ...runtime.run.payload import Payload, UploadData
from .local import LocalArtifacts, LocalFiles
from .port import ArtifactRef, File, RunArtifacts, RunFiles, file_id_of

RUN_FILES_PATH = "/compute/runs/{run_id}/files"
RUN_FILE_CONFIRM_PATH = RUN_FILES_PATH + "/{file_id}/confirm"
RUN_ARTIFACTS_PATH = "/compute/runs/{run_id}/artifacts"
UPLOAD_TIMEOUT = 60.0
PRECONDITION_FAILED = 412


class RunApi:
    """The run's own routes with the run's key. Each call opens its own client in the caller's
    event loop, so it works from an async `main` and from a sync one that runs its own loop."""

    def __init__(self, connection: Connection, run_id: str) -> None:
        self._connection = connection
        self._run_id = run_id

    def path(self, template: str, member: str, **ids: str) -> str:
        return api_path(template, member=member, what="run or file id", run_id=self._run_id, **ids)

    @asynccontextmanager
    async def client(self, member: str) -> AsyncIterator[Any]:
        from mobilerun_sdk import AsyncMobilerun

        base_url, api_key = self._connection.require_cloud(member)
        async with AsyncMobilerun(api_key=api_key, base_url=base_url) as client:
            yield client

    async def post(
        self,
        client: Any,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        from mobilerun_sdk import APIStatusError

        options: Any = {"headers": headers} if headers else {}
        try:
            response = await client.post(path, cast_to=object, body=body, options=options)
        except APIStatusError as exc:
            raise _refusal(exc) from None
        data: dict[str, Any] = response["data"]
        return data


def _refusal(exc: Any) -> RunOutputError:
    body = exc.body if isinstance(exc.body, dict) else {}
    code = body.get("code")
    message = body.get("message")
    retry_after = body.get("retryAfterSeconds")
    return RunOutputError.from_api(
        code if isinstance(code, str) else "api_error",
        message if isinstance(message, str) else "the request was refused",
        exc.status_code,
        retry_after if isinstance(retry_after, int | float) else None,
    )


class HostedFiles:
    """`ctx.files` of a hosted run."""

    def __init__(self, api: RunApi) -> None:
        self._api = api

    async def upload(
        self,
        name: str,
        mime_type: str,
        data: UploadData,
        *,
        idempotency_key: str | None = None,
    ) -> File:
        payload = Payload(data)
        key = idempotency_key if idempotency_key is not None else str(uuid4())
        async with self._api.client("files") as client:
            created = await self._api.post(
                client,
                self._api.path(RUN_FILES_PATH, "files"),
                body={"filename": name, "mimeType": mime_type, "sizeBytes": payload.size},
                headers={"Idempotency-Key": key},
            )
            # `upload` is null once the bytes are stored or the upload window is over.
            if created["upload"] is not None:
                try:
                    await _put(created["upload"], payload, key)
                finally:
                    # A retry with the same key measures the same file again.
                    payload.rewind()
            confirm = self._api.path(RUN_FILE_CONFIRM_PATH, "files", file_id=created["file"]["id"])
            confirmed = await self._api.post(client, confirm)
        return File.model_validate(confirmed)


async def _put(upload: dict[str, Any], payload: Payload, key: str) -> None:
    """One PUT with the signed headers and no others; the run's key never goes to this address."""
    import httpx  # hosted runs only: a base install has no httpx

    headers = dict(upload["headers"])
    lowered = {name.lower() for name in headers}
    if "content-length" not in lowered:
        headers["content-length"] = str(payload.size)
    try:
        async with httpx.AsyncClient(timeout=UPLOAD_TIMEOUT, follow_redirects=False) as http:
            response = await http.put(upload["url"], headers=headers, content=payload.chunks())
    except httpx.HTTPError as exc:
        # The message names the error type only: the address is a signed URL.
        raise FileUploadError(
            f"the upload request failed: {type(exc).__name__}", None, key
        ) from None
    if response.status_code == PRECONDITION_FAILED and "if-none-match" in lowered:
        return  # A create-only target refuses a second write: the bytes are already stored.
    if not response.is_success:
        raise FileUploadError(
            f"the upload was refused with status {response.status_code}",
            response.status_code,
            key,
        )


class HostedArtifacts:
    """`ctx.artifacts` of a hosted run."""

    def __init__(self, api: RunApi) -> None:
        self._api = api

    async def add(self, file: File | str) -> ArtifactRef:
        file_id = file_id_of(file)
        async with self._api.client("artifacts") as client:
            data = await self._api.post(
                client,
                self._api.path(RUN_ARTIFACTS_PATH, "artifacts"),
                body={"fileId": file_id},
            )
        return ArtifactRef.model_validate(data)


def run_outputs(
    connection: Connection, run_id: str, files_dir: str | None
) -> tuple[RunFiles, RunArtifacts]:
    """The platform's routes inside a hosted run; local sinks everywhere else."""
    if connection.platform:
        api = RunApi(connection, run_id)
        return HostedFiles(api), HostedArtifacts(api)
    return LocalFiles(files_dir), LocalArtifacts()
