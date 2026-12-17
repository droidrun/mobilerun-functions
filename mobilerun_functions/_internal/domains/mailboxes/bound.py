"""Core mailboxes bound to the runner loop: every call and every returned mailbox hops back."""

from __future__ import annotations

from datetime import datetime

from mobilerun_core.domains import Mailbox, Mailboxes, MailboxInfo
from mobilerun_core.models.mailbox import MailboxMessage

from ...runtime.common import LoopOwner


class LoopMailbox(Mailbox):
    def __init__(self, mailbox: Mailbox, owner: LoopOwner) -> None:
        self._mailbox = mailbox
        self._owner = owner

    @property
    def id(self) -> str:
        return self._mailbox.id

    @property
    def address(self) -> str | None:
        return self._mailbox.address

    async def wait_for_code(
        self,
        *,
        sender: str | None = None,
        timeout: float = 60,
        after: datetime | None = None,
    ) -> str:
        wait = self._mailbox.wait_for_code(sender=sender, timeout=timeout, after=after)
        return await self._owner.run(wait)

    async def messages(self) -> list[MailboxMessage]:
        return await self._owner.run(self._mailbox.messages())


class LoopMailboxes(Mailboxes):
    def __init__(self, mailboxes: Mailboxes, owner: LoopOwner) -> None:
        self._mailboxes = mailboxes
        self._owner = owner

    async def list(self) -> list[MailboxInfo]:
        return await self._owner.run(self._mailboxes.list())

    async def get(self, id: str) -> LoopMailbox:
        mailbox = await self._owner.run(self._mailboxes.get(id))
        return LoopMailbox(mailbox, self._owner)
