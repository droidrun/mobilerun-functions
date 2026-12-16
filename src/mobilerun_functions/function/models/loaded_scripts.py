"""Functions discovered in a Python source module."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mobilerun_functions.function.script import Script


@dataclass(frozen=True)
class LoadedScripts:
    scripts: list["Script"]
    marker: object
    marked: bool
