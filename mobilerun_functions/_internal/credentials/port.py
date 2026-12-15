from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice


@dataclass(frozen=True)
class CredentialInfo:
    """An account name and its field names, without values."""

    name: str
    fields: list[str]


class Credential(Protocol):
    """One selected account. Only field names are visible."""

    @property
    def package(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def fields(self) -> list[str]: ...
    async def type_field(self, device: AsyncDevice, field: str) -> None: ...


class Credentials(Protocol):
    """Credentials of the package declared with `binding(package=...)`."""

    async def list(self) -> list[CredentialInfo]: ...
    async def get(self, name: str) -> Credential: ...
