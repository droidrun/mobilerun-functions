"""Keep one SDK client's I/O on the event loop that created it."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar
from urllib.parse import quote

from .api.errors import NotAvailableError

T = TypeVar("T")
POLL_INTERVAL = 2.0
NOT_THE_RUN_DEVICE = "device is not the run's device"


class LoopOwner:
    """A sync `main` runs in a worker thread and reaches adapters through its own
    `asyncio.run`. The client belongs to the runner loop, so adapter I/O hops back to it."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop

    async def run(self, work: Coroutine[Any, Any, T]) -> T:
        owner = self._loop
        if owner is None or owner is asyncio.get_running_loop():
            return await work
        future = asyncio.run_coroutine_threadsafe(work, owner)
        return await asyncio.wrap_future(future)


def api_path(template: str, *, member: str, what: str, **ids: Any) -> str:
    segments = {key: str(value) for key, value in ids.items()}
    if any(value in ("", ".", "..") for value in segments.values()):
        raise NotAvailableError(member, f"{what} is not a valid path segment")
    return template.format(**{key: quote(value, safe="") for key, value in segments.items()})
