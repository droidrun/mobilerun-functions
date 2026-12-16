"""Result-file shapes the hosted worker reads."""

import json
from typing import Any, Literal

from pydantic import BaseModel


class RunFailure(BaseModel):
    code: str
    message: str
    retryable: bool = False


class RunEnvelope(BaseModel):
    ok: bool
    outcome: Literal["succeeded"] | None = None
    result: Any = None
    error: RunFailure | None = None

    @staticmethod
    def serialize(value: Any) -> str:
        """Encode a result or envelope with the worker's wire format."""
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    @classmethod
    def succeeded(cls, result: Any) -> "RunEnvelope":
        return cls(ok=True, outcome="succeeded", result=result)

    @classmethod
    def failed(cls, code: str, message: str, *, retryable: bool = False) -> "RunEnvelope":
        return cls(ok=False, error=RunFailure(code=code, message=message, retryable=retryable))

    def to_json(self) -> dict[str, Any]:
        """Success: {ok, outcome, result}. Failure: {ok, error}."""
        if self.ok:
            return {"ok": True, "outcome": self.outcome, "result": self.result}
        assert self.error is not None
        return {"ok": False, "error": self.error.model_dump()}
