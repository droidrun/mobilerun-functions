"""Device requested by a function."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Device:
    os: Literal["android", "ios"] = "android"
    country: str | None = None
