"""Run domain I/O on its owner loop; keep package and run-device restrictions here."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import AsyncIterable, AsyncIterator, Callable
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MethodType, SimpleNamespace
from typing import TYPE_CHECKING, Any

from mobilerun_core import SecretInputRejected
from mobilerun_core.domains import (
    CREDENTIAL_INPUT_REJECTED,
    Collection,
    Credential,
    CredentialFieldMissing,
    Interface,
    Mailbox,
    PhoneNumber,
    Proxy,
    ResourceNotFound,
    Task,
    Tasks,
    interface_of,
    ref,
    require_foreground,
)
from mobilerun_core.domains import type_credential as core_type_credential
from mobilerun_core.domains.cloud import NotFoundError, TaskManager, WaitFailureError, omit
from mobilerun_core.errors import LocalValidationError
from mobilerun_core.utils import canonical_uuid, quiet_logs

from .api.errors import NotAvailableError
from .common import NOT_THE_RUN_DEVICE, POLL_INTERVAL, LoopOwner
from .tasks import run_for_result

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
    stack: AsyncExitStack | None = None

    async def drain(self, source: Callable[[], AsyncIterable[Any]]) -> list[Any]:
        """Create and consume the iterator on its owner's loop."""
        async def work() -> list[Any]:
            return [row async for row in source()]

        return await self.owner.run(work())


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
                raise SecretInputRejected(CREDENTIAL_INPUT_REJECTED) from None
        resource = credential.__wrapped__ if isinstance(credential, _Bound) else credential
        await core_type_credential(device, resource, field)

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

    # copy probes for __setstate__ before restoring instance attributes.
    _interface: Interface | None = None

    def __init__(self, resource: Any, slot: Slot, interface: Interface | None = None) -> None:
        self.__wrapped__ = resource
        self._slot = slot
        self._interface = interface
        self._finished = False

    async def _type_credential(self, device: Device, field: str) -> None:
        await type_credential(device, self, field)

    def __getattr__(self, name: str) -> Any:
        interface = self._interface
        if interface is None:  # Message metadata has only id and info.
            raise AttributeError(name)
        if interface.cls is Mailbox and name == "wait_for_code":
            return self._wait_for_code
        if name == "kind":
            return interface.kind
        if name in interface.properties:
            if name == "messages":
                return SimpleNamespace(list=functools.partial(_message_metadata, self))
            return getattr(self.__wrapped__, name)
        for method in interface.methods:
            if name == method.__name__:
                return MethodType(_forward(method), self)
        if Collection in interface.cls.__mro__:
            if name == "get":
                return MethodType(_forward(Collection.get), self)
            if name == "list":
                return self._iterate
        raise AttributeError(name)

    async def _wait_for_code(
        self, *, sender: str | None = None, timeout: float = 60, after: datetime | None = None,
    ) -> str:
        otp = await self.wait_for_otp(
            sender=sender if sender is not None else omit,
            after=after if after is not None else omit,
            timeout=timeout, poll_interval=POLL_INTERVAL,
        )
        return str(otp.code)

    async def _iterate(self, **options: Any) -> AsyncIterator[Any]:
        for resource in await self._slot.drain(lambda: self.__wrapped__.list(**options)):
            yield _bind(resource, self._slot)

    @property
    def id(self) -> str:
        return str(self.__wrapped__.id)

    @property
    def info(self) -> Any:
        if self._interface is not None and self._interface.cls in (Proxy, PhoneNumber):
            # SDK detail rows may contain proxy credentials and device binding data.
            raise AttributeError("info")
        return self.__wrapped__.info

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"


async def _stop_unfinished(task: Any) -> None:
    if not task._finished:
        # Cleanup must not replace the script's error or cancellation.
        with suppress(Exception):
            async with asyncio.timeout(5):
                await task.stop()


# Method equality on repeated lookup requires the same underlying function.
@functools.cache
def _forward(original: Any) -> Any:
    name = original.__name__

    @functools.wraps(original)
    async def call(self: _Bound, *args: Any, **kwargs: Any) -> Any:
        slot = self._slot
        interface = self._interface
        assert interface is not None
        starts_task = interface.cls is Tasks and name == "run"

        if starts_task and "device" in kwargs:
            return await run_for_result(self, *args, **kwargs)

        async def work() -> Any:
            if starts_task:
                if kwargs.get("device_id") != getattr(slot.run_device, "id", None):
                    raise NotAvailableError("tasks", NOT_THE_RUN_DEVICE)
                # SDK body extras can replace the checked deviceId during serialization.
                if kwargs.get("extra_body") is not None and isinstance(
                    self.__wrapped__, TaskManager
                ):
                    raise NotAvailableError("tasks", "extra_body is not supported")
            return await getattr(self.__wrapped__, name)(*args, **kwargs)

        try:
            result = await slot.owner.run(work())
        except WaitFailureError as exc:
            if interface.cls is Task:
                self._finished = bool(getattr(exc.response, "terminal", False))
            raise
        if interface.cls is Task:
            if name == "wait":
                self._finished = bool(result.terminal)
            elif name == "stop":
                self._finished = bool(result.cancelled)
        elif starts_task or (interface.cls is Tasks and name == "get"):
            result = _bind(result, slot)
            if starts_task and slot.stack is not None:
                slot.stack.push_async_callback(_stop_unfinished, result)
        return result

    return call


async def _message_metadata(self: _Bound, **options: Any) -> AsyncIterator[Any]:
    if options and (self._interface is None or self._interface.cls is not PhoneNumber
                    or options.keys() - {"direction", "since"}):
        raise TypeError("unsupported message list options")
    for message in await self._slot.drain(lambda: self.__wrapped__.messages.list(**options)):
        # Only expose the listed row, never message I/O.
        yield _Bound(message, self._slot)


def _bind(resource: Any, slot: Slot) -> _Bound:
    return _Bound(resource, slot, interface_of(resource))


def bind(
    resource: Any,
    owner: LoopOwner,
    *,
    package: str | None = None,
    run_device: Device | None = None,
    local: bool = False,
    stack: AsyncExitStack | None = None,
) -> Any:
    return _bind(resource, Slot(owner, package, run_device, local, stack=stack))


class BoundCollection:
    """A resource collection: iterate and open on its owner loop, then bind handles."""

    def __init__(self, collection: Any, interface: type, slot: Slot) -> None:
        self._collection, self._interface, self._slot = collection, interface, slot

    @property
    def package_name(self) -> str | None:
        return self._slot.package

    async def type_field(self, device: Device, field: str, *, name: str | None = None) -> None:
        if self._interface is not Credential:
            raise AttributeError("type_field")
        if device is None or device is not self._slot.run_device:
            raise NotAvailableError(CREDENTIALS, NOT_THE_RUN_DEVICE)
        matches = [
            login async for login in self.list()
            if name is None or login.info.credential_name == name
            if any(row.field_type == field for row in login.info.fields)
        ]
        if not matches:
            raise NotAvailableError(CREDENTIALS, "credential field not found")
        if len(matches) > 1:
            raise NotAvailableError(CREDENTIALS, "multiple credentials match the field")
        await type_credential(device, matches[0], field)

    async def _rows(self, options: dict[str, Any]) -> list[Any]:
        slot = self._slot

        def source() -> Any:
            if self._interface is not Credential:
                return self._collection.list(**options)
            return self._collection.list(package_name=slot.package)

        try:
            return await slot.drain(source)
        except LocalValidationError as exc:
            raise NotAvailableError(CREDENTIALS, str(exc)) from None

    async def list(self, **options: Any) -> Any:
        if options and self._interface in (Proxy, PhoneNumber):
            raise TypeError("list() takes no options")
        rows = await self._rows(options)
        if self._interface is Credential:
            self._slot.listing = rows
        for resource in rows:
            yield _bind(resource, self._slot)

    async def get(self, id: str) -> Any:
        slot = self._slot
        if self._interface is Credential:
            try:
                wanted = id if slot.local else canonical_uuid(id, interface_of(Credential).kind)
            except ValueError:
                raise NotAvailableError(CREDENTIALS, NOT_FOUND) from None
            if slot.listing is None:
                slot.listing = await self._rows({})
            for resource in slot.listing:
                owner_id = (
                    resource.id
                    if slot.local
                    else canonical_uuid(ref(resource).id, interface_of(Credential).kind)
                )
                if owner_id == wanted:
                    break
            else:
                raise NotAvailableError(CREDENTIALS, NOT_FOUND)
            try:
                resource = await slot.owner.run(self._collection.get(wanted))
            except LocalValidationError as exc:
                raise NotAvailableError(CREDENTIALS, str(exc)) from None
            except (ResourceNotFound, NotFoundError, ValueError) as exc:
                # The SDK also rejects invalid returned credential metadata with ValueError.
                if slot.local and isinstance(exc, ValueError):
                    raise
                resource = None
            if resource is None or (slot.local and resource.package_name != slot.package):
                raise NotAvailableError(CREDENTIALS, NOT_FOUND) from None
        else:
            resource = await slot.owner.run(self._collection.get(id))
        # Keep package membership rows on the collection, never on a selected handle.
        return _bind(resource, replace(slot, listing=None))


def bind_collection(
    collection: Any,
    interface: type,
    owner: LoopOwner,
    *,
    package: str | None = None,
    run_device: Device | None = None,
    local: bool = False,
) -> BoundCollection:
    return BoundCollection(collection, interface, Slot(owner, package, run_device, local))
