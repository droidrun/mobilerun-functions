"""Validate Context declarations once, for both inspect and run."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, get_type_hints

from .bindings import AI, Binding, Credentials, Mailbox, Proxy, Tasks
from .context import _BINDING_OVERRIDES, Context, RunInfo
from .errors import EntryPointError

_RESERVED_CONTEXT_MEMBERS = (
    vars(Context).keys() | vars(Context(RunInfo())).keys()
) - _BINDING_OVERRIDES

INTERFACES = (Credentials, Mailbox, Proxy, Tasks, AI)
_IMPLEMENTATION_HINT = (
    "the implementation belongs in the local configuration; "
    "declare the interface type with binding(...)"
)


def is_device(interface: object) -> bool:
    """Whether `interface` is Core's `AsyncDevice`; a script that declares it imported Core."""
    core = sys.modules.get("mobilerun_core")
    async_device = getattr(core, "AsyncDevice", None)
    return async_device is not None and interface is async_device


@dataclass(frozen=True)
class Declaration:
    name: str
    interface: type
    options: Binding


def declarations(ctx: type[Context]) -> tuple[Declaration, ...]:
    if ctx is Context:
        return ()
    try:
        hints = get_type_hints(ctx)
    except Exception:
        raise EntryPointError("ctx: cannot resolve binding annotations") from None
    result = []
    seen: set[type] = set()
    packages: set[str] = set()
    for name, interface in hints.items():
        reserved = name.startswith("_") or name in _RESERVED_CONTEXT_MEMBERS
        if reserved:
            raise EntryPointError(f"{name}: reserved Context member; choose another name")
        default = getattr(ctx, name, Binding())
        known = interface in INTERFACES or is_device(interface)
        valid = known and isinstance(default, Binding)
        if not valid:
            raise EntryPointError(f"{name}: {_IMPLEMENTATION_HINT}")
        duplicate_resource = interface in seen and interface is not Credentials
        if duplicate_resource:
            raise EntryPointError(f"{name}: at most one {interface.__name__} binding is allowed")
        _validate_options(name, interface, default)
        if interface is Credentials:
            assert default.package is not None
            if default.package in packages:
                raise EntryPointError(f"{name}: credential packages must be distinct")
            packages.add(default.package)
        seen.add(interface)
        result.append(Declaration(name, interface, default))
    has_device = any(is_device(interface) for interface in seen)
    if Tasks in seen and not has_device:
        raise EntryPointError("tasks: requires an AsyncDevice binding")
    if Proxy in seen and not has_device:
        raise EntryPointError("proxy: requires an AsyncDevice binding")
    return tuple(result)


def _validate_options(name: str, interface: type, options: Binding) -> None:
    if interface is Credentials:
        if not (isinstance(options.package, str) and options.package):
            raise EntryPointError(f'{name}: Credentials requires binding(package="...")')
        if options.label is not None:
            raise EntryPointError(f'{name}: Credentials accepts only binding(package="...")')
        return
    if interface is Mailbox:
        if options.package is not None:
            raise EntryPointError(
                f'{name}: Mailbox accepts only binding() or binding(label="...")'
            )
        if options.label is not None and not (isinstance(options.label, str) and options.label):
            raise EntryPointError(f"{name}: Mailbox label must be a non-empty string")
        return
    if options.package is not None or options.label is not None:
        raise EntryPointError(f"{name}: {interface.__name__} accepts only binding()")


def requirements(items: tuple[Declaration, ...]) -> dict[str, Any]:
    interfaces = {item.interface for item in items}
    result: dict[str, Any] = {
        "device": any(is_device(interface) for interface in interfaces),
        "credentials": sorted({
            item.options.package for item in items if item.interface is Credentials
        }),
        "mailbox": Mailbox in interfaces,
        "proxy": Proxy in interfaces,
        "tasks": Tasks in interfaces,
        "ai": AI in interfaces,
    }
    for item in items:
        if item.interface is Mailbox and item.options.label is not None:
            result["mailboxLabel"] = item.options.label
    return result
