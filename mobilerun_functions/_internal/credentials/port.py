from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from mobilerun_core.domains import Credential


@dataclass(frozen=True)
class CredentialInfo:
    """An account name and its field names, without values."""

    name: str
    fields: list[str]


class Credentials(Protocol):
    """Credentials of the package declared with `binding(package=...)`."""

    async def list(self) -> list[CredentialInfo]: ...
    async def get(self, name: str) -> Credential: ...
