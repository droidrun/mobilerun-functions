from __future__ import annotations

from typing import Any, Protocol


class Proxy(Protocol):
    """The proxy of the run's device."""

    async def status(self) -> dict[str, Any]: ...


class ProxyAdapter:
    def __init__(self, client: Any, device_id: str) -> None:
        self._client = client
        self._device_id = device_id

    async def status(self) -> dict[str, Any]:
        response = await self._client.devices.proxy.status(self._device_id)
        result: dict[str, Any] = response.model_dump(mode="json", by_alias=True)
        return result


class FakeProxy:
    """A `Proxy` that reports the given status."""

    def __init__(self, status: dict[str, Any] | None = None) -> None:
        self._status = (
            status
            if status is not None
            else {"connected": True, "name": "fake-proxy", "protocol": "http"}
        )

    async def status(self) -> dict[str, Any]:
        return dict(self._status)
