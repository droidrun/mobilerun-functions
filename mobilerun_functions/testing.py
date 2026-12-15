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
from .bindings import CredentialInfo
from .context import RunInfo
from .errors import NotAvailableError
from .results import ExecutionResult
from .runner import RunOptions, run

if TYPE_CHECKING:
    import openai
    from mobilerun_core import AsyncDevice

__all__ = [
    "FakeAI",
    "FakeCredential",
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


class FakeCredential:
    """One fake login, recording field names without values."""

    def __init__(self, package: str, name: str, fields: Iterable[str]) -> None:
        self.package = package
        self.name = name
        self.fields = list(fields)
        self.typed: list[tuple[str, str, str]] = []

    async def type_field(self, device: AsyncDevice, field: str) -> None:
        if field not in self.fields:
            raise NotAvailableError("credentials", "credential field not found")
        self.typed.append((self.package, self.name, field))


class FakeCredentials:
    """A collection of fake accounts for one package."""

    def __init__(self, entries: Iterable[FakeCredential]) -> None:
        self._entries = {entry.name: entry for entry in entries}

    async def list(self) -> list[CredentialInfo]:
        return [CredentialInfo(item.name, item.fields.copy()) for item in self._entries.values()]

    async def get(self, name: str) -> FakeCredential:
        if name not in self._entries:
            raise NotAvailableError("credentials", "credential not found")
        return self._entries[name]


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
