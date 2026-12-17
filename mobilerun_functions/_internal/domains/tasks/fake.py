from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, TypeVar

from mobilerun_core.domains import Resource
from mobilerun_core.testing import FakeTasks as CoreFakeTasks
from pydantic import BaseModel

from ...runtime.api.results import ExecutionResult

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

T = TypeVar("T", bound=BaseModel)
CALL_KEYS = ("task", "device", "output", "max_steps", "timeout")


class FakeTasks(CoreFakeTasks):
    """Core's fake tasks; `calls` keeps the 0.2.x record (task, device, output, max_steps,
    timeout). `records` holds core's full record, with the resource references and options."""

    def __init__(self, **configured: Any) -> None:
        super().__init__(**configured)
        self.records: list[dict[str, Any]] = []

    async def run(
        self,
        task: str,
        *,
        device: AsyncDevice,
        resources: Sequence[Resource] = (),
        output: type[T] | None = None,
        max_steps: int | None = None,
        timeout: float | None = None,
        **options: Any,
    ) -> ExecutionResult[T]:
        recorded = len(self.calls)
        try:
            return await super().run(
                task, device=device, resources=resources, output=output,
                max_steps=max_steps, timeout=timeout, **options,
            )
        finally:
            # core appends before it validates the output: project the new record either way
            if len(self.calls) > recorded:
                record = self.calls.pop()
                self.records.append(record)
                self.calls.append({key: record[key] for key in CALL_KEYS})
