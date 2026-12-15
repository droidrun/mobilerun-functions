from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel

from ..api.results import ExecutionResult

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice


T = TypeVar("T", bound=BaseModel)

class FakeTasks:
    """A `Tasks` port that returns a configured result and records every call in `calls`.

    `output` is the structured result: a mapping validated into the model a call asks for with
    `output=`, or an instance of it. A call that asks for a model while none is configured
    raises `ValueError`, so a test notices. `success=False` returns no `output`, like the real one.
    """

    def __init__(
        self,
        *,
        answer: str | None = "done",
        output: Mapping[str, Any] | BaseModel | None = None,
        success: bool = True,
        steps: int | None = 1,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._answer = answer
        self._output = output
        self._success = success
        self._steps = steps

    async def run(
        self,
        task: str,
        *,
        device: AsyncDevice,
        output: type[T] | None = None,
        max_steps: int | None = None,
        timeout: float | None = None,
    ) -> ExecutionResult[T]:
        self.calls.append(
            {
                "task": task,
                "device": device,
                "output": output,
                "max_steps": max_steps,
                "timeout": timeout,
            }
        )
        structured: T | None = None
        if output is not None and self._success:
            if self._output is None:
                raise ValueError("FakeTasks has no `output` configured for this call")
            if isinstance(self._output, BaseModel):
                structured = output.model_validate(self._output.model_dump())
            else:
                structured = output.model_validate(self._output)
        return ExecutionResult(
            success=self._success,
            answer=self._answer,
            output=structured,
            steps=self._steps,
            task_id="fake-task",
            device="fake-device",
        )
