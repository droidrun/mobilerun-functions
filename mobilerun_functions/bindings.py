"""Declare resource needs independently of their local or cloud implementation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from pydantic import BaseModel

from .results import ExecutionResult

if TYPE_CHECKING:
    import openai
    from mobilerun_core import AsyncDevice

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class CredentialInfo:
    """An account name and its field names, without values."""

    name: str
    fields: list[str]


@dataclass(frozen=True)
class MailboxInfo:
    id: str
    address: str | None
    label: str | None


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


class Proxy(Protocol):
    """The proxy of the run's device."""

    async def status(self) -> dict[str, Any]: ...


class AI(Protocol):
    """OpenAI-compatible access to the platform AI, billed to the run's organization."""

    @property
    def base_url(self) -> str: ...
    @property
    def api_key(self) -> str: ...
    def openai(self) -> openai.AsyncOpenAI:
        """A new client for `base_url`; needs `mobilerun-functions[ai]`."""
        ...


class Tasks(Protocol):
    """Run natural-language tasks on the run's device; spends normal task usage."""

    async def run(
        self,
        task: str,
        *,
        device: AsyncDevice,
        output: type[T] | None = None,
        max_steps: int | None = None,
        timeout: float | None = None,
    ) -> ExecutionResult[T]: ...


@dataclass(frozen=True)
class Binding:
    package: str | None = None


if TYPE_CHECKING:
    def binding(*, package: str | None = None) -> Any: ...
else:
    def binding(*, package: str | None = None, **kwargs: Any) -> Any:
        """Declare a credential slot's app package."""
        if "label" in kwargs:
            from .errors import EntryPointError

            error = EntryPointError("binding(label=...) was removed")
            error.hint = "Declare a Mailbox and supply its id in --bindings-file."
            raise error
        for name in kwargs:
            raise TypeError(f"binding() got an unexpected keyword argument '{name}'")
        return Binding(package=package)  # Keep argument errors on binding().
