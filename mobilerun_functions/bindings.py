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


class Credentials(Protocol):
    """Credentials of the package declared with `binding(package=...)`."""

    async def list(self) -> list[dict[str, Any]]: ...
    async def type_field(
        self, device: AsyncDevice, field: str, *, name: str | None = None
    ) -> None: ...


class Mailbox(Protocol):
    """The owner's mailbox: the one labelled `binding(label=...)`, or their only mailbox."""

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
    label: str | None = None


def binding(*, package: str | None = None, label: str | None = None) -> Any:
    """A declaration, replaced by the runner before the entry point is called.

    `package` selects the credentials of an app; `label` selects the mailbox with that exact
    label. The two are mutually exclusive and each applies to one interface only.
    """
    return Binding(package=package, label=label)
