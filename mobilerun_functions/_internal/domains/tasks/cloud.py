"""Task execution on the run's existing device; no resource provisioning."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar
from uuid import uuid4

from mobilerun_core.domains import Resource, Tasks
from pydantic import BaseModel, ValidationError

from ...runtime.api.errors import NotAvailableError
from ...runtime.api.results import ExecutionResult
from ...runtime.common import NOT_THE_RUN_DEVICE, POLL_INTERVAL, api_path

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

T = TypeVar("T", bound=BaseModel)
S = TypeVar("S")
HOSTED_RESOURCES_REASON = "hosted run tasks do not take resources yet"
HOSTED_OPTIONS_REASON = "hosted run tasks do not take task options"
TASK_START_TIMEOUT = 30.0
TASK_TIMEOUT = 1800.0
RUN_TASK_TIMEOUT_MAX_S = 2700
RUN_TASKS_PATH = "/compute/runs/{run_id}/tasks"
RUN_TASK_PATH = RUN_TASKS_PATH + "/{task_id}"
RUN_TASK_TERMINAL = frozenset({"completed", "failed", "cancelled"})
RUN_TASK_REFUSALS = frozenset({
    "device_lease_not_held", "tasks_not_declared", "run_not_active", "device_not_in_run",
})


class BoundTasks(Tasks):
    """Core's public tasks for the run's device only: any other device is refused."""

    def __init__(self, tasks: Tasks, device: AsyncDevice) -> None:
        self._tasks = tasks
        self._device = device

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
        if device is not self._device:
            raise NotAvailableError("tasks", NOT_THE_RUN_DEVICE)
        return await self._tasks.run(
            task, device=device, resources=resources, output=output,
            max_steps=max_steps, timeout=timeout, **options,
        )


class RunTasks(Tasks):
    """The run's own task routes: the platform holds the device lease for the run."""

    def __init__(self, client: Any, device: AsyncDevice, run_id: str) -> None:
        self._client = client
        self._device = device
        self._api_path = partial(api_path, member="tasks", what="run or task id", run_id=run_id)
        self._path = self._api_path(RUN_TASKS_PATH)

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
        if resources:
            raise NotAvailableError("tasks", HOSTED_RESOURCES_REASON)
        if options:
            names = ", ".join(sorted(options))
            raise NotAvailableError("tasks", f"{HOSTED_OPTIONS_REASON}: {names}")
        device_id = self._device_id(device)
        body: dict[str, Any] = {"task": task, "deviceId": device_id}
        if output is not None:
            body["outputSchema"] = output.model_json_schema()
        if max_steps is not None:
            body["maxSteps"] = max_steps
        if timeout is not None:
            body["timeoutS"] = min(max(math.ceil(timeout), 1), RUN_TASK_TIMEOUT_MAX_S)
        options = {"headers": {"Idempotency-Key": str(uuid4())}, "timeout": TASK_START_TIMEOUT}
        started = await self._call(
            self._client.post(self._path, cast_to=object, body=body, options=options)
        )
        task_id = started["id"]
        task_path = self._api_path(RUN_TASK_PATH, task_id=task_id)

        async def fetch() -> Any:
            state = await self._call(self._client.get(task_path, cast_to=object))
            return state if state["status"] in RUN_TASK_TERMINAL else None

        async def stop() -> None:
            await self._client.post(f"{task_path}/cancel", cast_to=object)

        state: Any = await _poll(fetch, stop, timeout)
        # The public task id (readable with /v1/tasks); the run-task id only if no task started.
        public_id = state.get("taskId") or task_id
        return _execution_result(
            public_id, device_id, output, state.get("succeeded"), state.get("message"),
            state.get("output"), state.get("steps"),
        )

    def _device_id(self, device: AsyncDevice) -> str:
        device_id = device.device_id if device is self._device else None
        if device_id is None:
            raise NotAvailableError("tasks", NOT_THE_RUN_DEVICE)
        return str(device_id)

    async def _call(self, request: Awaitable[Any]) -> dict[str, Any]:
        from mobilerun_sdk import APIStatusError

        try:
            response = await request
        except APIStatusError as exc:
            code = exc.body.get("code") if isinstance(exc.body, dict) else None
            if code in RUN_TASK_REFUSALS:
                raise NotAvailableError("tasks", code) from None
            raise
        data: dict[str, Any] = response["data"]
        return data


async def _poll(
    fetch: Callable[[], Awaitable[S | None]],
    stop: Callable[[], Awaitable[None]],
    timeout: float | None,
) -> S:
    try:
        async with asyncio.timeout(TASK_TIMEOUT if timeout is None else timeout):
            while True:
                state = await fetch()
                if state is not None:
                    return state
                await asyncio.sleep(POLL_INTERVAL)
    except BaseException:
        try:
            async with asyncio.timeout(5):
                await stop()
        except Exception:
            pass  # Cleanup must not replace a timeout or cancellation.
        raise


def _execution_result(
    task_id: str,
    device_id: str,
    output: type[T] | None,
    succeeded: Any,
    message: Any,
    raw_output: Any,
    steps: Any,
) -> ExecutionResult[T]:
    parsed = None
    success = bool(succeeded)
    answer = message
    has_output = output is not None and raw_output is not None
    if has_output:
        assert output is not None
        try:
            parsed = output.model_validate(raw_output)
        except ValidationError:
            success = False
            answer = "task output does not match the output schema"
    return ExecutionResult[T](
        success=success,
        answer=answer,
        output=parsed,
        steps=steps,
        task_id=task_id,
        device=device_id,
    )
