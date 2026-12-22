"""Device access: connect the run's `mobilerun-core` `Device` on the runner loop."""

from __future__ import annotations

import importlib
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

from .api.errors import NotAvailableError
from .connection import Connection

if TYPE_CHECKING:
    from mobilerun_core import BackendKind, Device
    from mobilerun_core.domains.cloud import CloudClient

    from .api.context import DevicePlatform, DeviceTarget

_LOCAL_HINT = (
    "is not available: the local device backend is not installed "
    "(install mobilerun-functions[local])"
)


def _missing(reason: str) -> NotAvailableError:
    return NotAvailableError("device", reason)


async def open_cloud_client(
    stack: AsyncExitStack, connection: Connection, member: str
) -> CloudClient:
    base_url, api_key = connection.require_cloud(member)
    from mobilerun_core.domains.cloud import CloudClient

    return await stack.enter_async_context(CloudClient(api_key=api_key, base_url=base_url))


async def connect_device(
    stack: AsyncExitStack,
    device_id: str | None,
    *,
    target: DeviceTarget,
    platform: DevicePlatform | None,
    url: str | None,
    connection: Connection,
    client: CloudClient | None = None,
) -> Device:
    """Connect to the run's existing device and return the `mobilerun_core` device unchanged.

    The device closes before its client when the run exits.
    """
    if target == "local":
        return await _connect_local(stack, device_id, platform, url)
    return await _connect_cloud(stack, device_id, connection, client)


def _local_backend(platform: str | None, url: str | None) -> BackendKind:
    if platform == "ios":
        return "local-ios-http"
    return "local-android-http" if url else "local-android-adb"


async def _connect_local(
    stack: AsyncExitStack, device_id: str | None, platform: str | None, url: str | None
) -> Device:
    try:
        importlib.import_module("mobilerun_core_local")
    except ImportError:
        raise _missing(_LOCAL_HINT) from None
    # An explicit backend means a local run can never reach the cloud. No bearer: local
    # devices need none, and Portal tokens come from core's own environment variables.
    from mobilerun_core import LocalDevices

    devices = LocalDevices()
    backend = _local_backend(platform, url)
    try:
        device: Device = await devices.get(
            url or device_id, backend=backend, platform=platform, humanize=False
        )
    except ValueError as exc:
        raise _missing(f"is not available: {' '.join(str(exc).split())}") from None
    stack.push_async_callback(device.aclose)
    await device.observe(screenshot=False)
    return device


async def _connect_cloud(
    stack: AsyncExitStack, device_id: str | None, connection: Connection, client: CloudClient | None
) -> Device:
    if not device_id:
        raise _missing("is not available: this run has no device")
    from mobilerun_core import Devices
    if client is None:
        client = await open_cloud_client(stack, connection, "device")
    device = await Devices(client=client).get(device_id)
    stack.push_async_callback(device.aclose)
    await device.observe(screenshot=False)
    return device
