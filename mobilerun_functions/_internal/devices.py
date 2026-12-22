"""Cloud device lifecycle and run-owned device connections."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, suppress
from typing import Any, Unpack

import mobilerun_core as core
from mobilerun_core.domains import Device
from mobilerun_core.domains.cloud import (
    APIError,
    CloudClient,
    DeviceCreateParams,
    DeviceManager,
    ObjectReadyError,
)
from mobilerun_core.utils import cloud_error_boundary


class Devices:
    """Create, open, list and terminate the account's cloud devices."""

    def __init__(self, client: CloudClient, stack: AsyncExitStack) -> None:
        self._client = client
        self._devices = core.Devices(client=client)
        self._stack = stack

    async def create(
        self,
        *,
        ready_timeout: float = 300,
        idempotency_key: str | None = None,
        **params: Unpack[DeviceCreateParams],
    ) -> Device:
        """Create a device and wait for readiness. Use `body_country` to set its country."""
        # Keep SDK transport overrides and lifecycle controls out of the request parameters.
        unsupported = params.keys() - DeviceCreateParams.__annotations__.keys()
        if unsupported:
            raise TypeError(f"unexpected device create arguments: {', '.join(sorted(unsupported))}")
        proxy = params.get("proxy")
        if proxy and "country" in proxy.get("connect", {}):
            raise ValueError("use proxy.connect.id to attach an existing Mobilerun Connect proxy")
        try:
            with cloud_error_boundary(catches=APIError, operation="create"):
                # The SDK request type includes query_country, which the manager rejects.
                created = await DeviceManager(self._client).create(
                    ready_timeout=ready_timeout, idempotency_key=idempotency_key,
                    **params,  # type: ignore[misc]
                )
        except ObjectReadyError as error:
            if not error.disposed:
                error.add_note(f"Device {error.id} was not deleted")
            raise
        try:
            return await self.get(created.id)
        except BaseException as error:
            error.add_note(f"Created device: {created.id}")
            # Let the SDK shield and bound disposal without attaching its raw error to ours.
            with suppress(BaseException):
                await created.__aexit__(None, None, None)
            raise

    async def get(self, id: str) -> Device:
        """Open a run-owned lazy handle. SDK request errors propagate unchanged."""
        device = await self._devices.get(id)
        self._stack.push_async_callback(device.aclose)
        return device

    def list(self, **filters: Any) -> AsyncIterator[Device]:
        """Iterate matching account devices. SDK request errors propagate unchanged."""
        return self._devices.list(**filters)

    async def terminate(self, id: str) -> None:
        """Terminate the device through the cloud API."""
        with cloud_error_boundary(catches=APIError, operation="terminate"):
            await self._client.devices.terminate(id)
