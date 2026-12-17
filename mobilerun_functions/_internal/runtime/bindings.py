"""Put a resolved core resource on the runner loop and apply its slot rule.

One generic proxy serves every domain: it is built from `interface_of(resource)`, so a new
core interface binds without a change here. Every interface method runs through
`LoopOwner.run`, every property reads through, `id` and `ref()` pass through unchanged.
A slot rule, looked up by the interface's `kind`, may refuse a call before it reaches core.
"""

from __future__ import annotations

import functools
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from mobilerun_core import SecretInputRejected
from mobilerun_core.clients.cloud.helpers.resource_id import canonical_uuid
from mobilerun_core.domains import (
    Credential,
    CredentialFieldMissing,
    CredentialInfo,
    ResourceNotFound,
    interface_of,
)
from mobilerun_core.domains.credentials.typed_credential import REJECTED, TypedCredential
from mobilerun_core.errors.local import LocalValidationError
from mobilerun_core.utils.quiet import quiet_logs

from .api.errors import NotAvailableError
from .common import NOT_THE_RUN_DEVICE, LoopOwner

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice
    from mobilerun_core.domains.interface import Interface

CREDENTIALS = "credentials"
NOT_FOUND = "credential not found for the declared package"


@dataclass
class Slot:
    """What a slot declares and the run provides; the rules read it."""

    owner: LoopOwner
    package: str | None = None
    run_device: AsyncDevice | None = None
    local: bool = False
    listing: Sequence[CredentialInfo] | None = field(default=None, repr=False)


class Rule:
    """The default slot rule: nothing is refused, nothing is read differently."""

    refused: tuple[type[Exception], ...] = ()

    async def before(self, slot: Slot, method: str, args: tuple[Any, ...]) -> None:
        """Runs on the owner loop, before the call reaches core; raise to refuse it."""

    def read(self, slot: Slot, resource: Any, name: str) -> Any:
        return getattr(resource, name)

    async def list(self, slot: Slot, collection: Any, options: dict[str, Any]) -> Any:
        return await slot.owner.run(collection.list(**options))

    async def open(self, slot: Slot, collection: Any, id: str) -> Any:
        return await slot.owner.run(collection.get(id))


class CredentialRule(Rule):
    """A credential slot with a declared package: its own package, its own listing, the run's
    device, and only while the slot's package is in the foreground."""

    refused = (SecretInputRejected, CredentialFieldMissing)

    async def before(self, slot: Slot, method: str, args: tuple[Any, ...]) -> None:
        if method != "type_field":
            return
        device = args[0] if args else None
        if device is None or device is not slot.run_device:
            raise NotAvailableError(CREDENTIALS, NOT_THE_RUN_DEVICE)
        try:
            with quiet_logs():
                await TypedCredential.require_local_foreground(device, _declared(slot))
        except SecretInputRejected:
            raise
        except Exception:  # noqa: BLE001 - the driver's message may carry a secret.
            raise SecretInputRejected(REJECTED) from None

    def read(self, slot: Slot, resource: Any, name: str) -> Any:
        if name == "package":
            return slot.package
        return getattr(resource, name)

    async def list(self, slot: Slot, collection: Any, options: dict[str, Any]) -> Any:
        slot.listing = None
        return list(await self._rows(slot, collection))

    async def open(self, slot: Slot, collection: Any, id: str) -> Any:
        """Open the credential if the package listing of its owner includes it."""
        wanted = self._wanted(slot, id)
        if all(row.id != wanted for row in await self._rows(slot, collection)):
            raise NotAvailableError(CREDENTIALS, NOT_FOUND)
        try:
            credential = await slot.owner.run(collection.get(wanted))
        except ResourceNotFound:
            raise NotAvailableError(CREDENTIALS, NOT_FOUND) from None
        except LocalValidationError as exc:
            raise NotAvailableError(CREDENTIALS, str(exc)) from None
        if slot.local and credential.package != slot.package:
            raise NotAvailableError(CREDENTIALS, NOT_FOUND)
        return credential

    @staticmethod
    def _wanted(slot: Slot, id: str) -> str:
        """Local ids are exact `package/name`; cloud ids are UUIDs in core's canonical form."""
        if slot.local:
            return id
        try:
            return canonical_uuid(id, "credential")
        except ValueError:
            raise NotAvailableError(CREDENTIALS, NOT_FOUND) from None

    @staticmethod
    async def _rows(slot: Slot, collection: Any) -> Sequence[CredentialInfo]:
        """The package listing, read once per slot; `list()` refreshes it."""
        if slot.listing is not None:
            return slot.listing
        try:
            rows: Sequence[CredentialInfo] = await slot.owner.run(
                collection.list(package=slot.package)
            )
        except LocalValidationError as exc:
            raise NotAvailableError(CREDENTIALS, str(exc)) from None
        slot.listing = rows
        return rows


RULES: dict[str, Rule] = {Credential.kind: CredentialRule()}
DEFAULT_RULE = Rule()


def _declared(slot: Slot) -> str:
    assert slot.package is not None
    return slot.package


def rule_for(kind: str, slot: Slot) -> Rule:
    """A credential rule applies only to a slot that declares a package."""
    if slot.package is None:
        return DEFAULT_RULE
    return RULES.get(kind, DEFAULT_RULE)


class _Bound:
    """A resolved core resource, reached from any loop; `kind` and the interface come from
    the proxy class built for it."""

    kind: str

    def __init__(self, resource: Any, slot: Slot, rule: Rule) -> None:
        self._resource = resource
        self._slot = slot
        self._rule = rule

    @property
    def id(self) -> str:
        return str(self._resource.id)

    def ref(self) -> Any:
        return self._resource.ref()

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.id}>"


def _forward(name: str, original: Any) -> Any:
    @functools.wraps(original)
    async def call(self: _Bound, *args: Any, **kwargs: Any) -> Any:
        slot, rule, resource = self._slot, self._rule, self._resource

        async def work() -> Any:
            await rule.before(slot, name, args)
            return await getattr(resource, name)(*args, **kwargs)

        refusal = None
        try:
            return await slot.owner.run(work())
        except rule.refused as exc:
            refusal = str(exc)
        # raised outside the handler: no handled exception stays attached
        raise NotAvailableError(CREDENTIALS, refusal)

    return call


def _read(name: str) -> property:
    def get(self: _Bound) -> Any:
        return self._rule.read(self._slot, self._resource, name)

    return property(get)


_PROXIES: dict[type, type] = {}


def _proxy_class(interface: Interface) -> type:
    cached = _PROXIES.get(interface.cls)
    if cached is not None:
        return cached
    namespace: dict[str, Any] = {"kind": interface.kind}
    for method in interface.methods:
        namespace[method.__name__] = _forward(method.__name__, method)
    for name in interface.properties:
        namespace[name] = _read(name)
    proxy = type(f"Bound{interface.cls.__name__}", (_Bound, interface.cls), namespace)
    _PROXIES[interface.cls] = proxy
    return proxy


def bind(
    resource: Any,
    owner: LoopOwner,
    *,
    package: str | None = None,
    run_device: AsyncDevice | None = None,
    local: bool = False,
) -> Any:
    """Bind one core resource; its interface comes from core."""
    slot = Slot(owner, package, run_device, local)
    return _bind(resource, slot)


def _bind(resource: Any, slot: Slot) -> Any:
    interface = interface_of(resource)
    return _proxy_class(interface)(resource, slot, rule_for(interface.kind, slot))


class BoundCollection:
    """A core collection on the runner loop; `get(id)` returns a bound resource."""

    def __init__(self, collection: Any, kind: str, slot: Slot) -> None:
        self._collection = collection
        self._slot = slot
        self._rule = rule_for(kind, slot)

    @property
    def package(self) -> str | None:
        return self._slot.package

    async def list(self, **options: Any) -> Any:
        return await self._rule.list(self._slot, self._collection, options)

    async def get(self, id: str) -> Any:
        resource = await self._rule.open(self._slot, self._collection, id)
        return _bind(resource, self._slot)


def bind_collection(
    collection: Any,
    kind: str,
    owner: LoopOwner,
    *,
    package: str | None = None,
    run_device: AsyncDevice | None = None,
    local: bool = False,
) -> BoundCollection:
    """Bind a core collection of resources of `kind`."""
    return BoundCollection(collection, kind, Slot(owner, package, run_device, local))
