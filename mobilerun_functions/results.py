"""Task execution results."""

from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class ExecutionResult(BaseModel, Generic[T]):
    success: bool
    answer: str | None = None
    output: T | None = None
    steps: int | None = None
    task_id: str | None = None
    trajectory_path: str | None = None
    device: str
