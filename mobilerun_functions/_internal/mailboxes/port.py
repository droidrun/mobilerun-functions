from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class MailboxInfo:
    id: str
    address: str | None
    label: str | None


class Mailboxes(Protocol):
    """All mailboxes available to the run."""

    async def list(self) -> list[MailboxInfo]: ...
    async def get(self, id: str) -> Mailbox: ...


class Mailbox(Protocol):
    """One mailbox selected by id."""

    @property
    def address(self) -> str | None: ...
    async def wait_for_code(
        self,
        *,
        sender: str | None = None,
        timeout: float = 60,
        after: datetime | None = None,
    ) -> str: ...
