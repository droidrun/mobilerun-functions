"""Validate and execute a function entrypoint."""

import asyncio
import math
import os
import weakref
from collections.abc import Awaitable, Callable
from typing import Any

from mobilerun.core.extensions import Extension  # type: ignore[import-untyped]
from mobilerun.core.operator import CloudAgentOperator  # type: ignore[import-untyped]
from mobilerun_core import AsyncDevice
from pydantic import BaseModel, ValidationError

from mobilerun_functions.config.settings import RESULT_MAX_BYTES
from mobilerun_functions.errors import FunctionsError, InputError
from mobilerun_functions.function.context import Context
from mobilerun_functions.function.entry import FunctionEntry
from mobilerun_functions.function.files import HostedFiles
from mobilerun_functions.function.models.envelope import RunEnvelope

_used: weakref.WeakValueDictionary[int, Extension] = weakref.WeakValueDictionary()


class FunctionRunner:
    def __init__(self, entry: FunctionEntry, *, run_id: str | None = None) -> None:
        self.entry = entry
        self.run_id = run_id

    async def run(
        self,
        raw_input: dict[str, Any] | BaseModel,
        device: AsyncDevice | None = None,
        *,
        connect: Callable[[], Awaitable[AsyncDevice]] | None = None,
    ) -> RunEnvelope:
        extensions = self.entry.declaration.extensions
        for ext in extensions:
            key = id(ext)
            if _used.get(key) is ext:
                raise FunctionsError(
                    f"extensions of {self.entry.fn.__name__} were already used and closed; "
                    "one run per process. Create a new process or don't declare extensions."
                )
        for ext in extensions:
            key = id(ext)
            _used[key] = ext
        envelope: RunEnvelope | None = None
        try:
            try:
                validated = (
                    raw_input
                    if isinstance(raw_input, self.entry.input_model)
                    else self.entry.input_model.model_validate(raw_input)
                )
            except ValidationError as exc:
                raise InputError("Input validation failed") from exc
            except (Exception, SystemExit) as exc:
                envelope = RunEnvelope.failed(
                    "run_failed", f"input validation raised {type(exc).__name__}"
                )
                return envelope
            if self.entry.declaration.device and device is None and connect is not None:
                try:
                    device = await connect()
                except Exception as exc:
                    envelope = RunEnvelope.failed(
                        "device_connect_failed", f"Device connection failed: {type(exc).__name__}"
                    )
                    return envelope
            if self.entry.declaration.device and device is None:
                envelope = RunEnvelope.failed("device_required", "This script requires a device")
                return envelope
            try:
                selected = [ext for ext in extensions if ext.cloud_native]
                operator = CloudAgentOperator(
                    extensions=selected,
                    api_key=os.environ.get("MOBILERUN_API_KEY"),
                    base_url=os.environ.get("MOBILERUN_BASE_URL"),
                )
                files = HostedFiles(
                    self.run_id,
                    os.environ.get("MOBILERUN_API_KEY"),
                    os.environ.get("MOBILERUN_BASE_URL"),
                )
                ctx = Context(device, extensions, operator, files)
                positional = [ctx, validated] if self.entry.has_input else [ctx]
                if self.entry.is_async:
                    result = await self.entry.fn(*positional)
                else:
                    result = await asyncio.to_thread(self.entry.fn, *positional)
            except (Exception, SystemExit) as exc:
                envelope = RunEnvelope.failed("run_failed", f"main raised {type(exc).__name__}")
                return envelope
            try:
                result = self.entry.output.validate_python(result, strict=False)

                def check_finite(value: Any) -> None:
                    if isinstance(value, float) and not math.isfinite(value):
                        raise ValueError("non-finite output")
                    if isinstance(value, dict):
                        for item in value.values():
                            check_finite(item)
                    elif isinstance(value, (list, tuple, set, frozenset)):
                        for item in value:
                            check_finite(item)

                check_finite(self.entry.output.dump_python(result, mode="python"))
                result = self.entry.output.dump_python(result, mode="json")
                serialized = RunEnvelope.serialize(result)
            except (Exception, SystemExit):
                envelope = RunEnvelope.failed("invalid_output", "Output validation failed")
                return envelope
            if len(serialized.encode("utf-8")) > RESULT_MAX_BYTES:
                envelope = RunEnvelope.failed("result_too_large", "Result exceeds size limit")
                return envelope
            envelope = RunEnvelope.succeeded(result)
            return envelope
        finally:
            cancellation: asyncio.CancelledError | None = None
            close_failure: str | None = None
            for ext in extensions:
                try:
                    await ext.close()
                except asyncio.CancelledError as exc:
                    if cancellation is None:
                        cancellation = exc
                except (Exception, SystemExit):
                    if close_failure is None:
                        close_failure = type(ext).__name__
            if cancellation is not None:
                raise cancellation
            if close_failure is not None and envelope is not None and envelope.ok:
                failure = RunEnvelope.failed(
                    "run_failed", f"extension {close_failure} failed to close"
                )
                envelope.ok = False
                envelope.outcome = None
                envelope.result = None
                envelope.error = failure.error
