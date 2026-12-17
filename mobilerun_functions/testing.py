"""Run a script against fake adapters, without network, a device or credentials.

Every `Context` member a script declares is a port; the runner fills it with the local or the
cloud adapter. A test fills it with a fake instead. The device is Core's own `AsyncDevice`; a
test passes Core's `FakeDevice` (re-exported here) or a stdlib mock of that class::

    device = FakeDevice.build("fake-1")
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
from pathlib import Path
from typing import Any

from mobilerun_core.testing import FakeDevice, FakeDevices, FakeMailbox, FakeMailboxes

from ._internal.domains.credentials.fake import FakeCredential, FakeCredentials
from ._internal.domains.tasks.fake import FakeTasks
from ._internal.runtime.ai import FakeAI
from ._internal.runtime.api.context import RunInfo
from ._internal.runtime.api.errors import RunnerFault as RunnerFault
from ._internal.runtime.api.schema import input_schema as input_schema
from ._internal.runtime.api.schema import output_schema as output_schema
from ._internal.runtime.proxy import FakeProxy
from ._internal.runtime.run.runner import RunOptions, run

__all__ = [
    "FakeAI",
    "FakeCredential",
    "FakeCredentials",
    "FakeDevice",
    "FakeDevices",
    "FakeMailbox",
    "FakeMailboxes",
    "FakeProxy",
    "FakeTasks",
    "RunnerFault",
    "input_schema",
    "output_schema",
    "run_script",
]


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
    raises `RunnerFault`. Invalid scripts propagate `EntryPointError` or `SchemaError`;
    runner misuse propagates `RunnerFault`.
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
        envelope: dict[str, Any] = json.loads(result_file.read_text())
        return envelope
