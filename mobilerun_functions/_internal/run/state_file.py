"""Read the runner's optional versioned state file."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    TypeAdapter,
    ValidationError,
)

from ..api.context import State
from ..api.errors import RunnerFault


class _StateMeta(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    schema_: StrictInt = Field(validation_alias=AliasChoices("schema", "schema_"))


class _StateFile(BaseModel):
    version: StrictInt = 1
    meta: _StateMeta
    data: Any


_STATE_FILE: TypeAdapter[_StateFile | None] = TypeAdapter(_StateFile | None)


def _read_state(path: str | None) -> State:
    if path is None:
        return State(configured=False)
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return State(configured=True)
    except OSError as exc:
        raise RunnerFault(f"cannot read state file: {exc}") from exc
    try:
        parsed = _STATE_FILE.validate_json(raw)
    except ValidationError as exc:
        raise RunnerFault("state file must be null or {version, meta: {schema}, data}") from exc
    if parsed is None:
        return State(configured=True)
    return State(configured=True, previous=parsed.data, previous_schema=parsed.meta.schema_)
