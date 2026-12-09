"""Core 2 observation fakes: only the fields the adapter reads, in core 2's shape."""

from __future__ import annotations

import asyncio
import types
from typing import Any


def fake_observation(
    phone_state: dict[str, Any] | None = None, nodes: list[dict[str, Any]] | None = None
) -> Any:
    """An `Observation` stand-in: `elements[*].raw` and `raw_state["phone_state"]`."""
    elements = tuple(types.SimpleNamespace(raw=node) for node in nodes or ())
    raw_state = {} if phone_state is None else {"phone_state": phone_state}
    return types.SimpleNamespace(elements=elements, raw_state=raw_state)


async def _no_screenshot() -> bytes:
    raise AssertionError("the adapter never reads a screenshot")


async def _no_input_size(width: int, height: int) -> tuple[int, int]:
    return width, height


def _refuse(action: str, reason: str) -> Any:
    raise AssertionError(f"core refused {action}: {reason}")


def real_observation(payload: dict[str, Any]) -> Any:
    """A real core 2 `Observation`: core's own Android state provider reads `payload`.

    `payload` is what a driver's `get_ui_tree` returns (the cloud JSON as sent, or the Portal's
    `/state_full` body); core builds the elements, `raw` nodes and `raw_state` from it.
    """
    from mobilerun_core.devices.state.android import AndroidStateProvider
    from mobilerun_core.devices.state.native import ObservationSource

    async def read_tree(*, filter: bool) -> dict[str, Any]:
        return payload

    source = ObservationSource(
        device_id="dev-1",
        platform=lambda: "android",
        supported=lambda: {"get_ui_tree"},
        source_format=lambda: "portal",
        read_tree=read_tree,
        read_screenshot=_no_screenshot,
        input_coordinate_size=_no_input_size,
        refuse=_refuse,
    )
    return asyncio.run(AndroidStateProvider(source).get_state())
