"""Resources made available to a function run."""

from dataclasses import dataclass
from typing import TypeVar

from mobilerun.core.extensions import Extension  # type: ignore[import-untyped]
from mobilerun.core.operator import CloudAgentOperator  # type: ignore[import-untyped]
from mobilerun_core import AsyncDevice

from mobilerun_functions.function.files import HostedFiles

E = TypeVar("E", bound=Extension)


@dataclass(frozen=True)
class Context:
    """Resources available to a function run."""

    device: AsyncDevice | None
    extensions: tuple[Extension, ...]
    operator: CloudAgentOperator
    files: HostedFiles

    def extension(self, kind: type[E]) -> E:
        matches = [extension for extension in self.extensions if isinstance(extension, kind)]
        if not matches:
            raise LookupError(f"No extension of type {kind.__name__}")
        if len(matches) > 1:
            raise LookupError(
                f"Found {len(matches)} {kind.__name__} extensions; pick from ctx.extensions instead"
            )
        return matches[0]
