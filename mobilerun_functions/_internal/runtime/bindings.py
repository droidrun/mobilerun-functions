"""Run domain I/O on its owner loop; keep package and run-device restrictions here."""

from __future__ import annotations

import functools
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from mobilerun_core import SecretInputRejected
from mobilerun_core.domains import (
    CredentialFieldMissing,
    ResourceNotFound,
    Task,
    get_credential,
    interface_of,
    list_credentials,
    require_foreground,
)
from mobilerun_core.domains import ref as core_ref
from mobilerun_core.domains import type_credential as core_type_credential
from mobilerun_core.domains.credentials.type_credential import REJECTED
from mobilerun_core.domains.interface import Interface
from mobilerun_core.errors.local import LocalValidationError
from mobilerun_core.utils.cloud.resource_id import canonical_uuid
from mobilerun_core.utils.quiet import quiet_logs
from mobilerun_sdk import NotFoundError

from .api.errors import NotAvailableError
from .common import NOT_THE_RUN_DEVICE, LoopOwner

if TYPE_CHECKING:
    from mobilerun_core import Device

CREDENTIALS = "credentials"
NOT_FOUND = "credential not found for the declared package"


@dataclass
class Slot:
    owner: LoopOwner
    package: str | None = None
    run_device: Device | None = None
    local: bool = False
    listing: list[Any] | None = field(default=None, repr=False)


def _raw(resource: Any) -> Any:
    return resource._resource if isinstance(resource, _Bound) else resource


def ref(resource: Any) -> Any:
    """Use core's owner identity, including for a bound resource."""
    return core_ref(_raw(resource))


async def type_credential(device: Device, credential: Any, field: str) -> None:
    """Type through core on the binding's loop, after checking its slot and run device."""
    slot = credential._slot if isinstance(credential, _Bound) else Slot(LoopOwner())

    async def work() -> None:
        if isinstance(credential, _Bound) and (
            slot.run_device is None or device is not slot.run_device
        ):
            raise NotAvailableError(CREDENTIALS, NOT_THE_RUN_DEVICE)
        if slot.package is not None:
            try:
                with quiet_logs():
                    await require_foreground(device, slot.package)
            except SecretInputRejected:
                raise
            except Exception:  # the driver's message may carry a secret
                raise SecretInputRejected(REJECTED) from None
        await core_type_credential(_raw(device), _raw(credential), field)

    refusal = None
    try:
        await slot.owner.run(work())
        return
    except (SecretInputRejected, CredentialFieldMissing) as exc:
        refusal = str(exc)
    # No handled exception is retained by the public failure.
    raise NotAvailableError(CREDENTIALS, refusal)


class _Bound:
    """One generic interface proxy for resources and started tasks."""

    kind: str

    def __init__(self, resource: Any, slot: Slot) -> None:
        self._resource = resource
        self._slot = slot

    @property
    def id(self) -> str:
        return str(self._resource.id)

    @property
    def info(self) -> Any:
        return self._resource.info

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"


def _forward(name: str, original: Any) -> Any:
    @functools.wraps(original)
    async def call(self: _Bound, *args: Any, **kwargs: Any) -> Any:
        slot = self._slot

        async def work() -> Any:
            if self.kind == "tasks" and name == "run":
                if kwargs.get("device_id") != getattr(slot.run_device, "id", None):
                    raise NotAvailableError("tasks", NOT_THE_RUN_DEVICE)
            return await getattr(self._resource, name)(*args, **kwargs)

        result = await slot.owner.run(work())
        if self.kind == "tasks" and name == "run":
            return _bind(
                result, slot, Interface(Task, "task", (vars(Task)["wait"], vars(Task)["stop"]), ())
            )
        return result

    return call


def _read(name: str) -> property:
    def get(self: _Bound) -> Any:
        value = getattr(self._resource, name)
        if name == "messages":
            return BoundCollection(value, "message", self._slot)
        return value

    return property(get)


_PROXIES: dict[type, type] = {}


def _bind(resource: Any, slot: Slot, interface: Interface | None = None) -> Any:
    interface = interface or interface_of(resource)
    proxy = _PROXIES.get(interface.cls)
    if proxy is None:
        namespace: dict[str, Any] = {"kind": interface.kind}
        for method in interface.methods:
            namespace[method.__name__] = _forward(method.__name__, method)
        for name in interface.properties:
            namespace[name] = _read(name)
        proxy = type(f"Bound{interface.cls.__name__}", (_Bound, interface.cls), namespace)
        _PROXIES[interface.cls] = proxy
    return proxy(resource, slot)


def bind(
    resource: Any,
    owner: LoopOwner,
    *,
    package: str | None = None,
    run_device: Device | None = None,
    local: bool = False,
    interface: Interface | None = None,
) -> Any:
    return _bind(resource, Slot(owner, package, run_device, local), interface)


class BoundCollection:
    """A resource collection: iterate and open on its owner loop, then bind handles."""

    def __init__(self, collection: Any, kind: str, slot: Slot) -> None:
        self._collection, self._kind, self._slot = collection, kind, slot

    @property
    def package_name(self) -> str | None:
        return self._slot.package

    async def _rows(self, options: dict[str, Any]) -> list[Any]:
        slot = self._slot

        async def work() -> list[Any]:
            if self._kind == "credential":
                if slot.local:
                    source = self._collection.list(package_name=slot.package)
                else:
                    source = list_credentials(self._collection, package_name=slot.package)
            else:
                source = self._collection.list(**options)
            return [resource async for resource in source]

        try:
            return await slot.owner.run(work())
        except LocalValidationError as exc:
            raise NotAvailableError(CREDENTIALS, str(exc)) from None

    async def list(self, **options: Any) -> Any:
        rows = await self._rows(options)
        if self._kind == "credential":
            self._slot.listing = rows
        for resource in rows:
            yield resource if self._kind == "message" else _bind(resource, self._slot)

    async def get(self, id: str) -> Any:
        slot = self._slot
        if self._kind == "credential":
            try:
                wanted = id if slot.local else canonical_uuid(id, "credential")
            except ValueError:
                raise NotAvailableError(CREDENTIALS, NOT_FOUND) from None
            if slot.listing is None:
                slot.listing = await self._rows({})
            for resource in slot.listing:
                owner_id = resource.id if slot.local else core_ref(resource).id
                if owner_id == wanted:
                    break
            else:
                raise NotAvailableError(CREDENTIALS, NOT_FOUND)
            try:
                work = (self._collection.get(wanted) if slot.local
                        else get_credential(self._collection, wanted))
                resource = await slot.owner.run(work)
            except (ResourceNotFound, NotFoundError):
                raise NotAvailableError(CREDENTIALS, NOT_FOUND) from None
            except LocalValidationError as exc:
                raise NotAvailableError(CREDENTIALS, str(exc)) from None
            if slot.local and resource.package_name != slot.package:
                raise NotAvailableError(CREDENTIALS, NOT_FOUND)
        else:
            resource = await slot.owner.run(self._collection.get(id))
        return _bind(resource, slot)


def bind_collection(
    collection: Any,
    kind: str,
    owner: LoopOwner,
    *,
    package: str | None = None,
    run_device: Device | None = None,
    local: bool = False,
) -> BoundCollection:
    return BoundCollection(collection, kind, Slot(owner, package, run_device, local))
