"""Validate Context declarations once, for both inspect and run."""

from __future__ import annotations

import types
import typing
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, get_type_hints

from mobilerun_core.domains import (
    Credential,
    Credentials,
    Device,
    Mailbox,
    Mailboxes,
    PhoneNumber,
    PhoneNumbers,
    Proxies,
    Proxy,
    Tasks,
)

from ..ai import AI
from ..api.binding import LABEL_ERROR, Binding, valid_reference
from ..api.context import Context, RunInfo
from ..api.errors import EntryPointError
from ..devices import Devices

_RESERVED_CONTEXT_MEMBERS = vars(Context).keys() | vars(Context(RunInfo())).keys()

SINGULAR = (Credential, Mailbox, Proxy, PhoneNumber)
LOCAL_DOMAINS = (Proxy, Proxies)
MAILBOX_KINDS = (Mailbox, Mailboxes)
PHONE_NUMBER_KINDS = (PhoneNumber, PhoneNumbers)
KIND: dict[type, str] = {
    Mailbox: "mailbox", Credential: "credential",
    Mailboxes: "mailboxes", Credentials: "credentials",
    PhoneNumber: "phone_number", PhoneNumbers: "phone_numbers",
}
SLOTS = (*KIND, *LOCAL_DOMAINS)
INTERFACES = (*SLOTS, Tasks, AI, Devices)
CORE_DOMAINS_MODULE = "mobilerun_core.domains"
_IMPLEMENTATION_HINT = (
    "the implementation belongs in the local configuration; "
    "declare the interface type with binding(...)"
)


def is_device(interface: object) -> bool:
    """Whether `interface` is Core's `Device`."""
    return interface is Device


def declares_device(interfaces: Iterable[object]) -> bool:
    return any(is_device(interface) for interface in interfaces)


def _is_core_domain_type(interface: object) -> bool:
    """A core domain interface or implementation: a resource, not a device."""
    module = getattr(interface, "__module__", "")
    return interface in INTERFACES or module.startswith(CORE_DOMAINS_MODULE + ".")


def _is_other_core_device_type(interface: object) -> bool:
    """A `mobilerun_core` class or an optional/union of one: not the canonical device."""
    if typing.get_origin(interface) in (typing.Union, types.UnionType):
        return any(
            is_device(arg) or _is_other_core_device_type(arg) for arg in typing.get_args(interface)
        )
    module = getattr(interface, "__module__", "")
    from_core = isinstance(interface, type) and module.split(".")[0] == "mobilerun_core"
    return from_core and not is_device(interface) and not _is_core_domain_type(interface)


@dataclass(frozen=True)
class Declaration:
    name: str
    interface: type
    options: Binding
    many: bool

    @property
    def singular(self) -> bool:
        return self.interface in SINGULAR

    @property
    def slot(self) -> bool:
        return self.interface in SLOTS


def declarations(ctx: type[Context]) -> tuple[Declaration, ...]:
    if ctx is Context:
        return ()
    try:
        hints = get_type_hints(ctx)
    except Exception:
        raise EntryPointError("ctx: cannot resolve binding annotations") from None
    result = []
    seen: set[type] = set()
    for name, interface in hints.items():
        reserved = name.startswith("_") or name in _RESERVED_CONTEXT_MEMBERS
        if reserved:
            raise EntryPointError(f"{name}: reserved Context member; choose another name")
        many = typing.get_origin(interface) is list
        if many:
            args = typing.get_args(interface)
            valid_list = len(args) == 1 and args[0] in SINGULAR
            if not valid_list:
                raise EntryPointError(f"{name}: {_IMPLEMENTATION_HINT}")
            interface = args[0]
        default = getattr(ctx, name, Binding())
        if _is_other_core_device_type(interface):
            raise EntryPointError(f"{name}: declare the device as mobilerun_core.Device")
        known = interface in INTERFACES or is_device(interface)
        valid = known and isinstance(default, Binding)
        if not valid:
            raise EntryPointError(f"{name}: {_IMPLEMENTATION_HINT}")
        duplicate_resource = interface in seen and interface not in SLOTS
        if duplicate_resource:
            raise EntryPointError(f"{name}: at most one {interface.__name__} binding is allowed")
        _validate_options(name, interface, default, many)
        seen.add(interface)
        result.append(Declaration(name, interface, default, many))
    has_device = declares_device(seen)
    if Tasks in seen and not has_device:
        raise EntryPointError("tasks: requires a Device binding")
    return tuple(result)


def _validate_options(name: str, interface: type, options: Binding, many: bool) -> None:
    if options.label is not None:
        valid_label = interface is Mailbox and not many and options.package is None
        if not valid_label:
            raise EntryPointError(f"{name}: {LABEL_ERROR}")
        return
    if interface in (Credential, Credentials):
        if not valid_reference(options.package):
            raise EntryPointError(
                f"{name}: {'Credential' if interface is Credential else 'Credentials'} "
                'requires binding(package="...")'
            )
        return
    if options != Binding():
        raise EntryPointError(f"{name}: {interface.__name__} accepts only binding()")


def requirements(items: tuple[Declaration, ...]) -> dict[str, Any]:
    interfaces = {item.interface for item in items}
    slots = []
    packages = set()
    for item in items:
        if item.interface not in KIND:  # Only slots supported by the hosted runner.
            continue
        slot = {"name": item.name, "kind": KIND[item.interface], "many": item.many}
        if item.options.package is not None:
            slot["package"] = item.options.package
            packages.add(item.options.package)
        slots.append(slot)
    return {
        "device": declares_device(interfaces),
        "credentials": sorted(packages),
        "mailbox": bool(interfaces.intersection(MAILBOX_KINDS)),
        "slots": slots,
        "proxy": False,  # Retain the hosted wire field without requesting a proxy.
        "tasks": Tasks in interfaces,
        "ai": AI in interfaces,
    }
