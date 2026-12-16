from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from mobilerun_core.errors.resources import CredentialFieldMissing
from mobilerun_core.testing import FakeCredential as CoreFakeCredential

from ..api.errors import NotAvailableError
from .port import CredentialInfo

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice


class FakeCredential(CoreFakeCredential):
    """One fake login, recording field names without values; an unknown field is refused."""

    async def type_field(self, device: AsyncDevice, field: str) -> None:
        try:
            await super().type_field(device, field)
        except CredentialFieldMissing as exc:
            raise NotAvailableError("credentials", str(exc)) from None


class FakeCredentials:
    """A collection of fake accounts for one package."""

    def __init__(self, entries: Iterable[FakeCredential]) -> None:
        self._entries = {entry.name: entry for entry in entries}

    async def list(self) -> list[CredentialInfo]:
        return [CredentialInfo(item.name, list(item.fields)) for item in self._entries.values()]

    async def get(self, name: str) -> FakeCredential:
        if name not in self._entries:
            raise NotAvailableError("credentials", "credential not found")
        return self._entries[name]
