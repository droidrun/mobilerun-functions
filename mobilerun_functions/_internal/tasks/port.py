from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, TypeVar

from pydantic import BaseModel

from ..api.results import ExecutionResult

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice


T = TypeVar("T", bound=BaseModel)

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
