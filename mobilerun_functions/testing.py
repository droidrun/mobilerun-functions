"""Run a script against fake adapters, without network, a device or credentials.

Every `Context` member a script declares is a port; the runner fills it with the local or the
cloud adapter. A test fills it with a fake instead. The device is Core's own `AsyncDevice`, so
a test passes a stdlib mock of that class; there is no Functions fake for it::

    device = AsyncMock(spec=AsyncDevice)
    ctx = Ctx(RunInfo(), device=device, mailbox=FakeMailbox(codes=["123456"]))
    await main(Input(), ctx)

or runs the whole script file through the runner, with input and output validation::

    envelope = run_script("script.py", {"name": "Ada"}, mailbox=FakeMailbox(codes=["123456"]))

A port is any object with the interface's methods, so a test may also pass its own fake.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import deque
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel

from ._adapters.ai import AIAdapter
from .context import RunInfo
from .errors import NotAvailableError
from .results import ExecutionResult
from .runner import RunOptions, run

if TYPE_CHECKING:
    import openai
    from mobilerun_core import AsyncDevice

__all__ = [
    "FakeAI",
    "FakeCredentials",
    "FakeMailbox",
    "FakeProxy",
    "FakeTasks",
    "run_script",
]

T = TypeVar("T", bound=BaseModel)


class FakeMailbox:
    """A `Mailbox` that returns the queued `codes` in order; with none left it times out."""

    def __init__(
        self, address: str | None = "inbox@example.test", codes: Iterable[str] = ()
    ) -> None:
        self.address = address
        self.waits: list[dict[str, Any]] = []
        self._codes = deque(codes)

    async def wait_for_code(
        self,
        *,
        sender: str | None = None,
        timeout: float = 60,
        after: datetime | None = None,
    ) -> str:
        self.waits.append({"sender": sender, "timeout": timeout, "after": after})
        if not self._codes:
            raise TimeoutError("FakeMailbox has no code queued")
        return self._codes.popleft()


class FakeProxy:
    """A `Proxy` that reports the given status."""

    def __init__(self, status: dict[str, Any] | None = None) -> None:
        self._status = (
            status
            if status is not None
            else {"connected": True, "name": "fake-proxy", "protocol": "http"}
        )

    async def status(self) -> dict[str, Any]:
        return dict(self._status)


class FakeCredentials:
    """A `Credentials` port over `entries`: `{package: {name: {field: value}}}`.

    Like the real adapter, `list()` reports names and field names, never values, and
    `type_field` hands nothing back; what it would have typed is recorded in `typed` as
    `(package, name, field)`, without the value.
    """

    def __init__(self, entries: Mapping[str, Mapping[str, Mapping[str, str]]]) -> None:
        self._entries = {
            package: {name: dict(fields) for name, fields in named.items()}
            for package, named in entries.items()
        }
        self.typed: list[tuple[str, str, str]] = []

    async def list(self) -> list[dict[str, Any]]:
        return [
            {"package": package, "name": name, "fields": list(fields)}
            for package, named in self._entries.items()
            for name, fields in named.items()
        ]

    async def type_field(self, device: AsyncDevice, field: str, *, name: str | None = None) -> None:
        for package, named in self._entries.items():
            for entry_name, fields in named.items():
                if (name is None or entry_name == name) and field in fields:
                    self.typed.append((package, entry_name, field))
                    return
        raise NotAvailableError("credentials", "credential field not found")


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


class FakeAI:
    """An `AI` port with placeholder settings; `openai()` needs the `openai` package."""

    def __init__(
        self, base_url: str = "https://ai.example.test/v1/ai", api_key: str = "fake-api-key"
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def api_key(self) -> str:
        return self._api_key

    def openai(self) -> openai.AsyncOpenAI:
        return AIAdapter(self._base_url, self._api_key).openai()


def run_script(
    path: str | os.PathLike[str],
    input: Any = None,
    *,
    run_info: RunInfo | None = None,
    **ports: Any,
) -> dict[str, Any]:
    """Run the script at `path` like `python -m mobilerun_functions run` and return its envelope.

    Each name in `ports` must be a binding the script declares; it is given to the script as is
    and nothing is resolved for it. Bindings left out are resolved as in a normal local run, so
    pass every binding the script declares to stay offline. A name the script does not declare
    raises `RunnerFault`.
    """
    with tempfile.TemporaryDirectory(prefix="mobilerun-functions-test-") as tmp:
        input_file = Path(tmp) / "input.json"
        result_file = Path(tmp) / "result.json"
        input_file.write_text(json.dumps({} if input is None else input))
        run(
            RunOptions(
                path=os.fspath(path),
                input_file=str(input_file),
                result_file=str(result_file),
                run_info=run_info if run_info is not None else RunInfo(),
                ports=ports,
            )
        )
        if not result_file.exists():  # no entry point or invalid declarations: nothing written
            raise ValueError(f"{path} is not a valid script; run `inspect` for the reason")
        envelope: dict[str, Any] = json.loads(result_file.read_text())
        return envelope
