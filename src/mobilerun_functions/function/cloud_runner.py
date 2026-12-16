"""Resolve and run hosted functions through the cloud SDK."""

import ast
import asyncio
from uuid import UUID, uuid4

from mobilerun.clients.cloud.transport.client import cloud_client  # type: ignore[import-untyped]  # Framework lacks py.typed.
from mobilerun_sdk import AsyncMobilerun, NotFoundError, omit
from mobilerun_sdk.types.compute.functions.run_create_response import Data as CreatedRun
from mobilerun_sdk.types.compute.functions.version_retrieve_response import Data as Version
from mobilerun_sdk.types.compute.run_retrieve_response import Data as RetrievedRun
from mobilerun_sdk.types.compute.serverless_function import ServerlessFunction

from mobilerun_functions.config.settings import DEVICE_MARKER
from mobilerun_functions.errors import FunctionsError
from mobilerun_functions.function.models.device import Device


class FunctionCloudRunner:
    def __init__(
        self,
        client: AsyncMobilerun | None = None,
        *,
        timeout_seconds: float = 330,
        poll_seconds: float = 2,
    ) -> None:
        self._owned = client is None
        self._client: AsyncMobilerun = client if client is not None else cloud_client()
        self.timeout_seconds = timeout_seconds
        self.poll_seconds = poll_seconds
        self.run_id: str | None = None

    async def find_function(self, target: str) -> ServerlessFunction | None:
        try:
            UUID(target)
        except ValueError:
            page = 1
            while True:
                result = (await self._client.compute.functions.list(search=target, page=page)).data
                for item in result.items:
                    if item.name == target:
                        return item
                if not result.pagination.has_next:
                    return None
                page += 1
        try:
            return (await self._client.compute.functions.retrieve(target)).data
        except NotFoundError:
            return None

    async def run(
        self,
        function_id: str,
        inputs: dict[str, object],
        device_id: str | None,
        version: int,
    ) -> CreatedRun | RetrievedRun:
        self.run_id = None
        result: CreatedRun | RetrievedRun = (
            await self._client.with_options(max_retries=0).compute.functions.runs.create(
                function_id,
                input=inputs,
                version=version,
                idempotency_key=str(uuid4()),
                device_id=device_id if device_id is not None else omit,
            )
        ).data
        self.run_id = result.id
        async with asyncio.timeout(self.timeout_seconds):
            while result.status == "running":
                await asyncio.sleep(self.poll_seconds)
                result = (await self._client.compute.runs.retrieve(result.id)).data
        return result

    async def version(self, function_id: str, version: int) -> Version:
        return (
            await self._client.compute.functions.versions.retrieve(version, function_id=function_id)
        ).data

    async def device_spec(self, function_id: str, version: int) -> Device | None:
        source = (
            await self._client.compute.functions.source(function_id, version=version)
        ).data.source
        try:
            tree = ast.parse(source)
            assignments = [
                node
                for node in tree.body
                if isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == DEVICE_MARKER
                    for target in node.targets
                )
            ]
            if not assignments:
                return None
            if len(assignments) != 1:
                raise ValueError("duplicate marker")
            spec = ast.literal_eval(assignments[0].value)
            if (
                not isinstance(spec, dict)
                or set(spec) != {"os", "country"}
                or spec["os"] not in ("android", "ios")
                or (spec["country"] is not None and not isinstance(spec["country"], str))
            ):
                raise ValueError("invalid fields")
            return Device(os=spec["os"], country=spec["country"])
        except (SyntaxError, ValueError, TypeError, KeyError) as exc:
            raise FunctionsError(
                "Invalid deployed device specification; redeploy the script or pass --device ID"
            ) from exc

    async def cancel(self) -> None:
        if self.run_id is not None:
            await self._client.with_options(max_retries=0).compute.runs.cancel(
                self.run_id, idempotency_key=str(uuid4())
            )

    async def aclose(self) -> None:
        if self._owned:
            await self._client.close()
