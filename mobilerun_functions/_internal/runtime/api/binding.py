from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any


@dataclass(frozen=True)
class Binding:
    package: str | None = None


if TYPE_CHECKING:
    def binding(*, package: str | None = None) -> Any: ...
else:
    def binding(*, package: str | None = None, **kwargs: Any) -> Any:
        """Declare a credential slot's app package."""
        if "label" in kwargs:
            from .errors import EntryPointError

            error = EntryPointError("binding(label=...) was removed")
            error.hint = "Declare a Mailbox and supply its id in --bindings-file."
            raise error
        for name in kwargs:
            raise TypeError(f"binding() got an unexpected keyword argument '{name}'")
        return Binding(package=package)  # Keep argument errors on binding().
