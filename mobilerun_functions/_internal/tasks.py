"""Hosted task transport: keep execution under the run's device lease."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable
from functools import partial
from typing import TYPE_CHECKING, Any, Generic, TypeVar
from uuid import uuid4

from mobilerun_core.domains import Task, Tasks, wait_or_stop
from mobilerun_core.domains.cloud import TaskStatus, TaskStop, WaitFailureError
from pydantic import BaseModel, ValidationError

from .api.errors import NotAvailableError
from .common import NOT_THE_RUN_DEVICE, api_path

if TYPE_CHECKING:
    from mobilerun_core import Device

HOSTED_OPTIONS_REASON = "hosted run tasks do not take task options"
TASK_START_TIMEOUT = 30.0
RUN_TASKS_PATH = "/compute/runs/{run_id}/tasks"
RUN_TASK_PATH = RUN_TASKS_PATH + "/{task_id}"
RUN_TASK_TERMINAL = frozenset({"completed", "failed", "cancelled"})
RUN_TASK_REFUSALS = frozenset({
    "device_lease_not_held", "tasks_not_declared", "run_not_active", "device_not_in_run",
})


class RunTasks(Tasks):
    """The SDK task contract over the run-owned start/read/cancel routes."""

    def __init__(self, client: Any, device: Device, run_id: str) -> None:
        self._client = client
        self._device = device
        self._api_path = partial(api_path, member="tasks", what="run or task id", run_id=run_id)
        self._path = self._api_path(RUN_TASKS_PATH)

    async def run(
        self,
        *,
        device_id: str,
        task: str,
        output_schema: type[BaseModel] | dict[str, Any] | None = None,
        max_steps: int | None = None,
        execution_timeout: int | None = None,
        **options: Any,
    ) -> _RunTask:
        if options:
            names = ", ".join(sorted(options))
            raise NotAvailableError("tasks", f"{HOSTED_OPTIONS_REASON}: {names}")
        body: dict[str, Any] = {"task": task, "deviceId": device_id}
        if output_schema is not None:
            body["outputSchema"] = (output_schema.model_json_schema()
                                    if isinstance(output_schema, type) else output_schema)
        if max_steps is not None:
            body["maxSteps"] = max_steps
        if execution_timeout is not None:
            body["timeoutS"] = execution_timeout
        request_options = {"headers": {"Idempotency-Key": str(uuid4())},
                           "timeout": TASK_START_TIMEOUT}
        started = await self._call(self._client.post(
            self._path, cast_to=object, body=body, options=request_options,
        ))
        return _RunTask(self, started)

    def list(self) -> AsyncIterator[_RunTask]:
        raise NotAvailableError("tasks", "hosted run tasks do not support list")

    async def get(self, id: str) -> _RunTask:
        raise NotAvailableError("tasks", "hosted run tasks do not support get")

    async def _call(self, request: Awaitable[Any]) -> dict[str, Any]:
        from mobilerun_core.domains.cloud import APIStatusError

        try:
            response = await request
        except APIStatusError as exc:
            code = exc.body.get("code") if isinstance(exc.body, dict) else None
            if code in RUN_TASK_REFUSALS:
                raise NotAvailableError("tasks", code) from None
            raise
        data: dict[str, Any] = response["data"]
        return data


class _RunTask(Task):
    """One hosted task, with SDK status and wait/stop semantics."""

    def __init__(self, tasks: RunTasks, state: dict[str, Any]) -> None:
        self._run_task_id: str = state["id"]
        self._public_id: str | None = state.get("taskId")
        self._tasks = tasks
        self._path = tasks._api_path(RUN_TASK_PATH, task_id=self._run_task_id)

    @property
    def id(self) -> str:
        return self._public_id or self._run_task_id

    async def wait(
        self, *, timeout: float = 600, poll_interval: float = 1,
    ) -> TaskStatus:
        async with asyncio.timeout(timeout):
            while True:
                state = await self._tasks._call(
                    self._tasks._client.get(self._path, cast_to=object)
                )
                self._public_id = state.get("taskId") or self._public_id
                if state["status"] in RUN_TASK_TERMINAL:
                    result = TaskStatus.model_validate({
                        **{field.alias or name: state.get(field.alias or name)
                           for name, field in TaskStatus.model_fields.items()
                           if (field.alias or name) in state},
                        "terminal": True,
                    })
                    if result.status != "completed":
                        raise WaitFailureError(result)
                    return result
                await asyncio.sleep(poll_interval)

    async def stop(self) -> TaskStop:
        state = await self._tasks._call(
            self._tasks._client.post(f"{self._path}/cancel", cast_to=object)
        )
        self._public_id = state.get("taskId") or self._public_id
        return TaskStop(cancelled=True)


T = TypeVar("T", bound=BaseModel)


class ExecutionResult(BaseModel, Generic[T]):
    success: bool
    answer: str | None = None
    output: T | None = None
    steps: int | None = None
    task_id: str | None = None
    trajectory_path: str | None = None
    device: str


async def run_for_result(
    bound: Any,
    task: str,
    *,
    device: Device,
    output: type[T] | None = None,
    max_steps: int | None = None,
    timeout: float | None = None,
) -> ExecutionResult[T]:
    """The published device-object call waits for completion on the same bound task."""
    if device is None or device is not bound._slot.run_device:
        raise NotAvailableError("tasks", NOT_THE_RUN_DEVICE)
    options: dict[str, Any] = {}
    if output is not None:
        options["output_schema"] = output.model_json_schema()
    if max_steps is not None:
        options["max_steps"] = max_steps
    if isinstance(bound.__wrapped__, RunTasks):
        if timeout is not None:
            options["execution_timeout"] = math.ceil(timeout)
    else:
        options["timeout"] = TASK_START_TIMEOUT
    handle = await bound.run(task=task, device_id=device.id, **options)
    if timeout is None:
        status = await wait_or_stop(handle)
    else:
        status = await wait_or_stop(handle, timeout=timeout)
    success = bool(status.succeeded)
    answer = status.message
    parsed = None
    has_output = output is not None and status.output is not None
    if has_output:
        assert output is not None
        try:
            parsed = output.model_validate(status.output)
        except ValidationError:
            success = False
            answer = "task output does not match the output schema"
    return ExecutionResult[T](
        success=success, answer=answer, output=parsed, steps=status.steps,
        task_id=handle.id, device="CloudDevice",
    )
