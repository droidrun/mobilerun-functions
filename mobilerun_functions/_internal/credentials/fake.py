from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from ..api.errors import NotAvailableError
from .port import CredentialInfo

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice


class FakeCredential:
    """One fake login, recording field names without values."""

    def __init__(self, package: str, name: str, fields: Iterable[str]) -> None:
        self.package = package
        self.name = name
        self.fields = list(fields)
        self.typed: list[tuple[str, str, str]] = []

    async def type_field(self, device: AsyncDevice, field: str) -> None:
        if field not in self.fields:
            raise NotAvailableError("credentials", "credential field not found")
        self.typed.append((self.package, self.name, field))


class FakeCredentials:
    """A collection of fake accounts for one package."""

    def __init__(self, entries: Iterable[FakeCredential]) -> None:
        self._entries = {entry.name: entry for entry in entries}

    async def list(self) -> list[CredentialInfo]:
        return [CredentialInfo(item.name, item.fields.copy()) for item in self._entries.values()]

    async def get(self, name: str) -> FakeCredential:
        if name not in self._entries:
            raise NotAvailableError("credentials", "credential not found")
        return self._entries[name]
