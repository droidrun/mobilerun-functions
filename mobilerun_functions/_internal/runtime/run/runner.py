"""The `run` command: validate input, call the entry point, write the result envelope.

Exit codes: 0 success; 1 the run failed (an error envelope was written: a `ScriptError`, or one
of the reserved codes `script_error`, `output_invalid`, `result_too_large`, `state_too_large`,
`dataset_too_large`, `cancelled`); 2 `input_invalid`; 3 no valid entry point (no result file);
64 runner fault (bad flags or an unreadable or unwritable file, no result file).
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from ...domains.files.dataset import DatasetFile, DatasetSink
from ...domains.files.hosted import run_outputs
from ..api.context import Context, RunInfo
from ..api.errors import RunnerFault as RunnerFault
from ..constants import RESULT_MAX_BYTES, STATE_MAX_BYTES
from ..script.contract import inspect_entry
from ..script.entry import EntryPoint
from ..script.loader import ScriptImportError, load_script
from ..script.validate import validation_details
from .bindings_file import Selection, read_bindings
from .cancellation import CANCELLED_MESSAGE, _Cancellation, _Cancelled
from .connection import Connection
from .envelope import (
    _echo_input,
    _failure,
    _failure_from_exception,
    _serialise_result,
    _size_failure,
    _success_envelope,
)
from .io import atomic_write_text, dumps_json, one_line
from .resolution import call_bound
from .state_file import _read_state

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INPUT_INVALID = 2
EXIT_NO_ENTRY_POINT = 3
EXIT_RUNNER_FAULT = 64


@dataclass
class RunOptions:
    path: str
    input_file: str
    result_file: str
    run_info: RunInfo
    state_file: str | None = None
    dataset_file: str | None = None
    cloud: bool = False
    bindings_file: str | None = None
    files_dir: str | None = None
    # Explicit values for declared bindings (see `Context`); these are not resolved.
    ports: Mapping[str, Any] = field(default_factory=dict)


def _read_input(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise RunnerFault(f"cannot read input file: {exc}") from exc


def _call(
    entry: EntryPoint, model_input: BaseModel, ctx: Context,
    connection: Connection, bindings: dict[str, Selection],
) -> Any:
    if entry.bindings:
        return asyncio.run(call_bound(entry, model_input, ctx, connection, bindings))
    args = (model_input, ctx) if entry.takes_ctx else (model_input,)
    result = entry.func(*args)
    if entry.is_async:
        result = asyncio.run(result)
    return result


def _execute(
    entry: EntryPoint, opts: RunOptions, dataset: DatasetFile | None,
    input_echo: dict[str, Any], connection: Connection,
) -> tuple[dict[str, Any], int]:
    bindings = read_bindings(entry, opts.bindings_file, connection.cloud)
    state = _read_state(opts.state_file)
    raw_input = _read_input(opts.input_file)
    files, artifacts = run_outputs(connection, opts.run_info.run_id, opts.files_dir)
    try:
        ctx = entry.context_model(
            run=opts.run_info, state=state, dataset=DatasetSink(dataset, entry.item_type),
            files=files, artifacts=artifacts,
            **opts.ports,
        )
    except TypeError as exc:
        if not opts.ports:
            raise
        raise RunnerFault(str(exc)) from exc
    try:
        try:
            model_input = entry.input_model.model_validate_json(raw_input)
        except ValidationError as exc:
            return _failure(
                "input_invalid",
                f"input does not match the input schema ({exc.error_count()} error(s))",
                details=validation_details(exc, entry.input_model),
            ), EXIT_INPUT_INVALID
        # Capture before script code can change the model; keep it even after cancellation.
        echoed_input = _echo_input(model_input)
        if echoed_input is not None:
            input_echo["input"] = echoed_input
        value = _call(entry, model_input, ctx, connection, bindings)
        result, failure = _serialise_result(entry, value)
        if failure is not None:
            return failure, EXIT_FAILED
        if entry.output_kind == "dataset":
            result = ctx.dataset.finish(result)
    except (Exception, SystemExit) as exc:
        # ScriptError stays typed; anything else raised by script code or its validators and
        # serializers is a script_error.
        return _failure_from_exception(exc), EXIT_FAILED
    if entry.output_kind != "dataset":
        failure = _size_failure(result, RESULT_MAX_BYTES, "result_too_large", "result")
        if failure is not None:
            return failure, EXIT_FAILED
    saved = state.saved
    if saved is not None:
        failure = _size_failure(saved.data, STATE_MAX_BYTES, "state_too_large", "state")
        if failure is not None:
            return failure, EXIT_FAILED
    return _success_envelope(result, ctx.partial_reason, saved), EXIT_OK


def _write_envelope(path: str, envelope: dict[str, Any]) -> None:
    try:
        atomic_write_text(path, dumps_json(envelope))
    except OSError as exc:
        raise RunnerFault(f"cannot write result file: {exc}") from exc


def _open_dataset_file(path: str | None) -> DatasetFile | None:
    if path is None:
        return None
    try:
        return DatasetFile(path)
    except OSError as exc:
        raise RunnerFault(f"cannot write dataset file: {exc}") from exc


def _run_script(
    opts: RunOptions, dataset: DatasetFile | None, input_echo: dict[str, Any],
    connection: Connection,
) -> tuple[dict[str, Any], int]:
    try:
        entry = load_script(opts.path)
    except OSError as exc:
        raise RunnerFault(f"cannot read script: {exc}") from exc
    except ScriptImportError as exc:
        return _failure_from_exception(exc.original), EXIT_FAILED
    inspect_entry(entry)
    return _execute(entry, opts, dataset, input_echo, connection)


def run(opts: RunOptions) -> int:
    """Run the script; returns the process exit code.

    SIGTERM ends the run with a `cancelled` envelope (exit 1), whatever the script does after
    the signal; the dataset file keeps its complete lines.
    """
    connection = Connection.capture(opts.cloud)
    cancellation = _Cancellation()
    cancellation.install()
    dataset = None
    input_echo: dict[str, Any] = {}
    try:
        dataset = _open_dataset_file(opts.dataset_file)
        try:
            envelope, code = _run_script(opts, dataset, input_echo, connection)
            cancellation.disarm()
        except _Cancelled:
            pass
        if cancellation.requested:
            envelope, code = _failure("cancelled", CANCELLED_MESSAGE), EXIT_FAILED
        if dataset is not None:
            dataset.finalise()
            envelope["dataset"] = dataset.stats()
        if "input" in input_echo:
            envelope["input"] = input_echo["input"]
        _write_envelope(opts.result_file, envelope)
        if not envelope["ok"]:
            error = envelope["error"]
            details = error.get("details", [])
            suffix = " " + dumps_json(details) if details else ""
            sys.stderr.write(one_line(f"error {error['code']}: {error['message']}{suffix}") + "\n")
        return code
    finally:
        cancellation.restore()
        if dataset is not None:
            dataset.close()
