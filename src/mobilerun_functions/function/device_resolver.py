"""Select an existing ready device for a function."""

from typing import Any

from mobilerun.clients.cloud.transport.client import cloud_client  # type: ignore[import-untyped]
from mobilerun_sdk import AsyncMobilerun
from mobilerun_sdk.types.device_list_response import Item as DeviceItem

from mobilerun_functions.errors import DeviceUnavailableError
from mobilerun_functions.function.models.device import Device


class DeviceResolver:
    """Resolve existing devices without creating or changing them."""

    def __init__(self, client: AsyncMobilerun | None = None) -> None:
        self._owned = client is None
        self._client: AsyncMobilerun = client if client is not None else cloud_client()

    async def resolve(self, spec: Device) -> str:
        matches: list[DeviceItem] = []
        page = 1
        while True:
            if spec.country is None:
                result = await self._client.devices.list(page=page, platform=spec.os)
            else:
                result = await self._client.devices.list(
                    page=page, platform=spec.os, country=spec.country
                )
            matches.extend(result.items or [])
            if not result.pagination.has_next:
                break
            page += 1
        ready = sorted(
            (
                item
                for item in matches
                if item.state == "ready" and item.billing_strategy in {"subscription", "minute"}
            ),
            key=lambda item: (item.billing_strategy != "subscription", item.created_at, item.id),
        )
        if ready:
            return str(ready[0].id)
        message = (
            f"No running device matches Device(os={spec.os!r}, country={spec.country!r}). "
            "Use a subscription device or an already-running device, or pass --device ID."
        )
        stopped = sorted(
            (
                item
                for item in matches
                if item.state == "stopped" and item.billing_strategy == "subscription"
            ),
            key=lambda item: (item.created_at, item.id),
        )
        if stopped:
            message += f" Matching device is stopped: {stopped[0].id}."
        raise DeviceUnavailableError(message)

    async def __aenter__(self) -> "DeviceResolver":
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self._owned:
            await self._client.close()
