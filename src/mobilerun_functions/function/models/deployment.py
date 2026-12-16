"""Outcome of pushing a function to the server."""

from typing import Literal

from pydantic import BaseModel

DeployStatus = Literal["created", "updated", "unchanged", "rejected"]


class Deployment(BaseModel):
    function_id: str
    version_id: str | None = None
    status: DeployStatus
    error: str | None = None
    routine_id: str | None = None
    deleted_routine_id: str | None = None
    device_id: str | None = None
    warning: str | None = None
