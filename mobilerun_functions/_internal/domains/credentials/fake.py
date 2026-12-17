from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from mobilerun_core.errors.resources import CREDENTIAL_NO_FIELD
from mobilerun_core.testing import FakeCredential as CoreFakeCredential

from ...runtime.api.errors import NotAvailableError
from .port import CredentialInfo

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice


class FakeCredential(CoreFakeCredential):
    """One fake login, recording field names without values; an unknown field is refused."""

    @property
    def fields(self) -> list[str]:  # type: ignore[override]  # 0.2.x scripts compare to a list
        return list(super().fields)

    async def type_field(self, device: AsyncDevice, field: str) -> None:
        # Never delegated: core's fake may check the foreground app; this fake (0.2.x) does not.
        if field not in self.fields:
            raise NotAvailableError("credentials", CREDENTIAL_NO_FIELD)
        self.typed.append((self.package, self.name, field))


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
