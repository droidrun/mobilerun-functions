from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any


@dataclass(frozen=True)
class Binding:
    package: str | None = None
    label: str | None = None


LABEL_ERROR = "a nonblank label is valid only on a single Mailbox without a package"


def valid_reference(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


if TYPE_CHECKING:
    def binding(*, package: str | None = None, label: str = ...) -> Any: ...
else:
    def binding(*, package: str | None = None, **kwargs: Any) -> Any:
        """Declare a credential package or a default mailbox label."""
        invalid_label = "label" in kwargs and not valid_reference(kwargs["label"])
        if invalid_label:
            from .errors import EntryPointError

            raise EntryPointError(LABEL_ERROR)
        label = kwargs.pop("label", None)
        for name in kwargs:
            raise TypeError(f"binding() got an unexpected keyword argument '{name}'")
        return Binding(package=package, label=label)
