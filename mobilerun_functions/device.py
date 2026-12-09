"""Device access: connect the run's `mobilerun-core` `AsyncDevice` on the runner loop."""

from __future__ import annotations

import importlib
import os
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

from .errors import NotAvailableError

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

    from .context import DevicePlatform, DeviceTarget

# Set by the platform. The key is a placeholder; the platform attaches the real credential
# to outbound API requests, so this package never handles a real one.
API_BASE_URL_ENV = "MOBILERUN_BASE_URL"
# Older platform executors set this name; it is read only when `API_BASE_URL_ENV` is unset or empty.
LEGACY_API_BASE_URL_ENV = "MOBILERUN_API_BASE_URL"
API_KEY_ENV = "MOBILERUN_API_KEY"
# Older platform executors set this name; it is read only when `API_KEY_ENV` is unset or empty.
LEGACY_API_KEY_ENV = "MOBILERUN_CLOUD_API_KEY"


_LOCAL_HINT = (
    "is not available: the local device backend is not installed "
    "(install mobilerun-functions[local])"
)
_CORE_HINT = (
    "is not available: mobilerun-core is not installed (install mobilerun-functions[device])"
)


# The one gated Core action a function may run; every other gated action is refused.
ALLOWED_GATED_ACTION = "device.tap_element"


def _missing(reason: str) -> NotAvailableError:
    return NotAvailableError("device", reason)


def device_gate(action: str, args: dict[str, Any]) -> None:
    """Core's approval gate for a function: approve `tap_element`, refuse the rest."""
    if action == ALLOWED_GATED_ACTION:
        return
    from mobilerun_core.hitl import deny_all

    deny_all(action, args)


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


def _cloud_connection() -> tuple[str | None, str | None]:
    return (
        os.environ.get(API_BASE_URL_ENV) or os.environ.get(LEGACY_API_BASE_URL_ENV),
        os.environ.get(API_KEY_ENV) or os.environ.get(LEGACY_API_KEY_ENV),
    )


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
