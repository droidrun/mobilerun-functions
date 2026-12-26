"""The generic binding: one proxy for every core interface, one slot rule per kind.

Core's own fakes are the resources; a recording subclass notes the loop each call ran on.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import threading
from collections.abc import Iterator
from typing import ClassVar, Protocol
from unittest.mock import AsyncMock

import pytest
from mobilerun_core import Device
from mobilerun_core.domains import Credential, Mailbox, ref
from mobilerun_core.testing import FakeCredential, FakeCredentials, FakeMailbox, FakeMailboxes
from mobilerun_sdk import AsyncMobilerun
from mobilerun_sdk.sdk import AsyncMailbox
from native_core import FOCUSED_FIELD, local_payload, phone_state, real_observation

from mobilerun_functions import NotAvailableError, type_credential
from mobilerun_functions._internal.bindings import bind, bind_collection
from mobilerun_functions._internal.common import LoopOwner

FOREGROUND_OTHER = "the credential's package is not in the foreground; open it first"


@pytest.fixture
def runner_loop() -> Iterator[asyncio.AbstractEventLoop]:
    """The loop that owns the clients, running in its own thread."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join()
    loop.close()


class LoopMailbox(FakeMailbox):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.loops = []
        original = self.messages.list

        async def listing():
            self.loops.append(asyncio.get_running_loop())
            async for message in original():
                yield message
        self.messages.list = listing


class LoopCredential(FakeCredential):
    async def _read_value(self, field, app=None):
        self.loops.append(asyncio.get_running_loop())
        return await super()._read_value(field, app)


def device_showing(package: str) -> AsyncMock:
    device = AsyncMock(spec=Device)
    device.observe.return_value = real_observation(
        local_payload(phone_state(package=package), FOCUSED_FIELD)
    )
    return device


@pytest.mark.parametrize("clone", [copy.copy, copy.deepcopy])
def test_copied_binding_keeps_method_bound_to_copy(clone):
    original = bind(FakeMailbox(id="mailbox-1"), LoopOwner())
    copied = clone(original)

    assert copied is not original
    assert copied.wait_for_otp.__self__ is copied
    assert ref(copied) == ref(original)


def test_foreign_wrapper_cannot_redirect_credential_input():
    login = FakeCredential("com.example", "work", ["password"])
    other = FakeCredential("com.example", "other", ["password"])
    login.__wrapped__ = other
    device = device_showing("com.example")

    asyncio.run(type_credential(device, login, "password"))

    assert login.typed == [("com.example", "work", "password")]
    assert other.typed == []


def test_selected_mailbox_method_keeps_its_owner_and_interface_signature():
    mailbox = AsyncMailbox(AsyncMock(spec=AsyncMobilerun), "mailbox-1")
    bound = bind(mailbox, LoopOwner())
    selected = bound.wait_for_otp

    assert inspect.ismethod(selected)
    assert selected.__self__ is bound
    assert selected == bound.wait_for_otp
    assert inspect.signature(selected) == inspect.signature(Mailbox.wait_for_otp.__get__(bound))
    assert inspect.unwrap(bound) is mailbox
    assert ref(bound) == ref(mailbox)


@pytest.mark.parametrize("name", ["delete", "api"])
def test_bound_mailbox_hides_undeclared_sdk_members(name):
    mailbox = AsyncMailbox(AsyncMock(spec=AsyncMobilerun), "mailbox-1")
    assert hasattr(mailbox, name)
    bound = bind(mailbox, LoopOwner())

    with pytest.raises(AttributeError):
        getattr(bound, name)


def test_a_bound_mailbox_call_runs_on_the_owner_loop_and_properties_read_through(runner_loop):
    mailbox = LoopMailbox("a@example.test", id="mailbox-1")
    bound = bind(mailbox, LoopOwner(runner_loop))

    async def read():
        return [message async for message in bound.messages.list()]

    assert asyncio.run(read()) == []
    assert mailbox.loops == [runner_loop]
    assert (bound.id, bound.address, bound.kind) == ("mailbox-1", "a@example.test", "mailbox")


def test_a_bound_credential_call_runs_on_the_owner_loop_and_the_slot_package_reads_through(
    runner_loop,
):
    login = LoopCredential(
        "com.example", "work", ["password"], id="6da5233b-3521-4ead-abe8-11fe784881fd",
    )
    login.loops = []
    device = device_showing("com.example")
    bound = bind(login, LoopOwner(runner_loop), package="com.example", run_device=device)
    asyncio.run(type_credential(device, bound, "password"))
    assert login.loops == [runner_loop]
    assert (bound.id, bound.info.credential_name,
            tuple(f.field_type for f in bound.info.fields), bound.package_name) == (
        "work", "work", ("password",), "com.example",
    )
    assert ref(bound).id == "6da5233b-3521-4ead-abe8-11fe784881fd"


def test_a_collection_get_returns_a_bound_resource_and_list_runs_on_the_owner_loop(runner_loop):
    mailbox = LoopMailbox("a@example.test", id="mailbox-1")
    boxes = bind_collection(FakeMailboxes(mailbox), Mailbox, LoopOwner(runner_loop))

    async def use():
        rows = [row async for row in boxes.list()]
        opened = await boxes.get("mailbox-1")
        _ = [message async for message in opened.messages.list()]
        return rows, opened

    rows, opened = asyncio.run(use())
    assert [(row.id, row.address) for row in rows] == [("mailbox-1", "a@example.test")]
    assert mailbox.loops == [runner_loop]
    assert opened is not mailbox and opened.id == "mailbox-1"


def test_a_credential_types_only_while_the_slot_package_is_in_the_foreground(runner_loop):
    login = FakeCredential("com.example", "work", ["password"])
    owner = LoopOwner(runner_loop)
    elsewhere, shown = device_showing("com.other"), device_showing("com.example")

    async def type_into(device):
        bound = bind(login, owner, package="com.example", run_device=device)
        await type_credential(device, bound, "password")

    with pytest.raises(NotAvailableError, match=FOREGROUND_OTHER):
        asyncio.run(type_into(elsewhere))
    assert login.typed == []
    asyncio.run(type_into(shown))
    assert login.typed == [("com.example", "work", "password")]


def test_a_credential_refuses_a_device_that_is_not_the_run_device(runner_loop):
    login = FakeCredential("com.example", "work", ["password"])
    run_device, other = device_showing("com.example"), device_showing("com.example")
    bound = bind(login, LoopOwner(runner_loop), package="com.example", run_device=run_device)
    with pytest.raises(NotAvailableError, match="device is not the run's device"):
        asyncio.run(type_credential(other, bound, "password"))
    assert login.typed == []


def test_a_credentials_collection_opens_only_ids_the_owner_lists_for_its_package(runner_loop):
    mine = FakeCredential("com.example", "work", ["password"])
    theirs = FakeCredential("com.other", "work", ["password"])
    store = bind_collection(
        FakeCredentials([mine, theirs]), Credential, LoopOwner(runner_loop),
        package="com.example",
    )

    async def use():
        opened = await store.get(ref(mine).id)
        with pytest.raises(NotAvailableError, match="credential not found"):
            await store.get(ref(theirs).id)
        with pytest.raises(NotAvailableError, match="credential not found"):
            await store.get("com.example/work")
        return opened

    opened = asyncio.run(use())
    assert opened.id == "work"
    assert inspect.unwrap(opened) is mine


class Counter(Protocol):
    """A test-local interface: its own `kind`, one async method, one property."""

    kind: ClassVar[str] = "counter"

    @property
    def id(self) -> str: ...

    @property
    def label(self) -> str: ...

    async def bump(self, by: int = 1) -> int: ...


class LocalCounter(Counter):
    def __init__(self) -> None:
        self.total = 0
        self.loops: list[asyncio.AbstractEventLoop] = []

    @property
    def id(self) -> str:
        return "counter-1"

    @property
    def label(self) -> str:
        return "clicks"

    async def bump(self, by: int = 1) -> int:
        self.loops.append(asyncio.get_running_loop())
        self.total += by
        return self.total


def test_an_interface_unknown_to_functions_binds_without_a_change_here(runner_loop):
    from mobilerun_core.domains import interface_of

    counter = LocalCounter()
    bound = bind(counter, LoopOwner(runner_loop))

    assert asyncio.run(bound.bump(by=3)) == 3

    assert counter.loops == [runner_loop]
    assert interface_of(bound).cls is Counter
    assert (bound.id, bound.label, bound.kind) == ("counter-1", "clicks", "counter")
