"""Device access: connect the run's `mobilerun-core` `AsyncDevice` on the runner loop."""

from __future__ import annotations

import importlib
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

from ._connection import API_BASE_URL_ENV, API_KEY_ENV
from .errors import NotAvailableError

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

    from .context import DevicePlatform, DeviceTarget

_LOCAL_HINT = (
    "is not available: the local device backend is not installed "
    "(install mobilerun-functions[local])"
)
_CORE_HINT = (
    "is not available: mobilerun-core is not installed (install mobilerun-functions[device])"
)


def _missing(reason: str) -> NotAvailableError:
    return NotAvailableError("device", reason)


GATE_DENIAL = (
    "not allowed in Functions runs; only tap_element and "
    "installs by app identifier (AppIdentity) without reinstall from the device owner's "
    "app library or the Mobilerun store are approved"
)


def _is_store_install(action: str, args: dict[str, Any]) -> bool:
    from mobilerun_core import AppIdentity

    return (
        action == "device.install_app"
        and isinstance(args.get("source"), AppIdentity)
        and args.get("reinstall") is False
    )


def device_gate(action: str, args: dict[str, Any]) -> None:
    """Approve element taps and identifier installs without reinstall; refuse other actions."""
    if action == "device.tap_element":
        return
    if _is_store_install(action, args):
        return
    from mobilerun_core.hitl import HitlDenied

    raise HitlDenied(action, reason=GATE_DENIAL)


async def connect_device(
    stack: AsyncExitStack,
    device_id: str | None,
    *,
    target: DeviceTarget,
    platform: DevicePlatform | None,
    url: str | None,
    connection: tuple[str | None, str | None],
) -> AsyncDevice:
    """Connect to the run's existing device and return the `mobilerun_core` device unchanged.

    The factory is entered on `stack`, so leaving the stack closes the device and its client.
    """
    if target == "local":
        return await _connect_local(stack, device_id, platform, url)
    return await _connect_cloud(stack, device_id, connection)


def _local_backend(platform: str | None, url: str | None) -> str:
    if platform == "ios":
        return "local-ios-http"
    return "local-android-http" if url else "local-android-adb"


async def _connect_local(
    stack: AsyncExitStack, device_id: str | None, platform: str | None, url: str | None
) -> AsyncDevice:
    try:
        core = importlib.import_module("mobilerun_core")
        importlib.import_module("mobilerun_core_local")
    except ImportError:
        raise _missing(_LOCAL_HINT) from None
    # An explicit backend means a local run can never reach the cloud. No bearer: local
    # devices need none, and Portal tokens come from core's own environment variables.
    client = await stack.enter_async_context(core.AsyncMobilerun(hitl_gate=device_gate))
    backend = _local_backend(platform, url)
    try:
        device: AsyncDevice = await client.connect(
            device_id, backend=backend, url=url, humanize=False
        )
    except ValueError as exc:
        raise _missing(f"is not available: {' '.join(str(exc).split())}") from None
    return device


async def _connect_cloud(
    stack: AsyncExitStack, device_id: str | None, connection: tuple[str | None, str | None]
) -> AsyncDevice:
    if not device_id:
        raise _missing("is not available: this run has no device")
    try:
        core = importlib.import_module("mobilerun_core")
    except ImportError:
        raise _missing(_CORE_HINT) from None
    base_url, api_key = connection
    absent = [
        name for name, value in ((API_BASE_URL_ENV, base_url), (API_KEY_ENV, api_key)) if not value
    ]
    if absent:
        raise _missing(f"is not available: {' and '.join(absent)} not set")
    client = await stack.enter_async_context(
        core.AsyncMobilerun(bearer=api_key, base_url=base_url, hitl_gate=device_gate)
    )
    device: AsyncDevice = await client.connect(device_id, backend="cloud", humanize=False)
    return device
