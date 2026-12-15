from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from datetime import datetime
from typing import Any


class FakeMailbox:
    """A `Mailbox` that returns the queued `codes` in order; with none left it times out."""

    def __init__(
        self, address: str | None = "inbox@example.test", codes: Iterable[str] = ()
    ) -> None:
        self.address = address
        self.waits: list[dict[str, Any]] = []
        self._codes = deque(codes)

    async def wait_for_code(
        self,
        *,
        sender: str | None = None,
        timeout: float = 60,
        after: datetime | None = None,
    ) -> str:
        self.waits.append({"sender": sender, "timeout": timeout, "after": after})
        if not self._codes:
            raise TimeoutError("FakeMailbox has no code queued")
        return self._codes.popleft()
