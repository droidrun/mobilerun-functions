"""Empty input for scripts that take only a context."""

from pydantic import BaseModel, ConfigDict


class EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
