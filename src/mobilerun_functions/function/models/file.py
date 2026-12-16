"""A file saved by a function run."""

from pydantic import BaseModel, ConfigDict


class File(BaseModel):
    """A cloud run file."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    mime_type: str
    size_bytes: int
