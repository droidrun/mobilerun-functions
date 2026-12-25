"""Result envelopes, serialization and contract limits."""

from __future__ import annotations

import json
import sys
import traceback
from typing import Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from ..api.context import StateSnapshot
from ..api.errors import (
    ERROR_CODE_PATTERN,
    RESERVED_ERROR_CODES,
    DatasetItemInvalidError,
    DatasetTooLargeError,
    ScriptError,
)
from ..constants import ERROR_MESSAGE_MAX_CHARS, INPUT_ECHO_MAX_BYTES
from ..io import dumps_json, one_line
from ..script.entry import EntryPoint
from ..script.validate import revalidate, validation_details

_UNSET = object()


def _failure(
    code: str,
    message: str,
    retryable: bool = False,
    details: Any = _UNSET,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code,
        "message": str.__str__(message)[:ERROR_MESSAGE_MAX_CHARS],
        "retryable": retryable,
    }
    if details is not _UNSET:
        error["details"] = details
    return {"ok": False, "error": error}


_UNFORMATTABLE = "error message could not be formatted"


def _script_error_code(code: Any) -> str:
    """The script's code if it is well formed and not reserved, else `script_error`."""
    if isinstance(code, str):
        normalised = str.__str__(code)  # a plain str: a subclass could lie in `==`
        if ERROR_CODE_PATTERN.fullmatch(normalised) and normalised not in RESERVED_ERROR_CODES:
            return normalised
    sys.stderr.write(
        "warning: ScriptError code '"
        + one_line(code)
        + "' is invalid or reserved; reported as script_error\n"
    )
    return "script_error"


def _failure_from_exception(exc: BaseException) -> dict[str, Any]:
    """The envelope for `exc`; never raises, whatever the exception's own methods do."""
    try:
        if isinstance(exc, ScriptError):
            return _failure(_script_error_code(exc.code), str(exc.message), bool(exc.retryable))
        if isinstance(exc, DatasetTooLargeError):
            return _failure("dataset_too_large", str(exc))
        if isinstance(exc, DatasetItemInvalidError):
            return _failure("output_invalid", str(exc), details=exc.details)
        traceback.print_exception(exc, file=sys.stderr)
        return _failure("script_error", f"{type(exc).__name__}: {exc}")
    except Exception:
        return _failure("script_error", _UNFORMATTABLE)


def _size_failure(value: Any, limit: int, code: str, what: str) -> dict[str, Any] | None:
    size = len(dumps_json(value).encode("utf-8"))
    if size <= limit:
        return None
    return _failure(code, f"{what} is {size} bytes; the limit is {limit}")


def _serialise_result(entry: EntryPoint, value: Any) -> tuple[Any, dict[str, Any] | None]:
    """Return `(result_json, failure)`; failure is set when the value breaks the contract."""
    model = entry.output_model
    if model is None:
        if value is not None:
            return None, _failure(
                "output_invalid",
                "the entry point returned a value but declares no output model",
            )
        return None, None
    if value is None:
        if not entry.allows_none and entry.output_kind == "value":
            return None, _failure(
                "output_invalid", "returned None; annotate the return type as `Output | None`"
            )
        return None, None
    try:
        # Instances are validated again: they may come from model_construct or have been
        # changed after construction.
        validated = revalidate(TypeAdapter(model), value)
    except ValidationError as exc:
        return None, _failure(
            "output_invalid",
            f"the return value does not match {model.__name__}",
            details=validation_details(exc, model),
        )
    # JSON text first: pydantic writes NaN and infinity as null. Keys are the serialization
    # names, the ones `outputSchema` advertises.
    return json.loads(validated.model_dump_json(by_alias=True)), None


def _success_envelope(
    result: Any, partial_reason: str | None, saved: StateSnapshot | None
) -> dict[str, Any]:
    envelope: dict[str, Any] = {"ok": True, "outcome": "succeeded"}
    if partial_reason is not None:
        envelope["outcome"] = "partial"
        envelope["partialReason"] = partial_reason[:ERROR_MESSAGE_MAX_CHARS]
    envelope["result"] = result
    if saved is not None:
        envelope["state"] = {"meta": {"schema": saved.schema}, "data": saved.data}
    return envelope


def _echo_input(model_input: BaseModel) -> dict[str, Any] | None:
    """The `input` of the envelope, or `None` when it is too big or not valid JSON.

    Never raises: the input is a courtesy and must not change how a run ends.
    """
    try:
        value = model_input.model_dump(mode="json", by_alias=True)
        if len(dumps_json(value).encode("utf-8")) > INPUT_ECHO_MAX_BYTES:
            return None
    except Exception:
        return None
    return value
