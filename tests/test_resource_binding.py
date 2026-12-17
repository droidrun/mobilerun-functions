"""The generic binding: one proxy for every core interface, one slot rule per kind.

Core's own fakes are the resources; a recording subclass notes the loop each call ran on.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from typing import ClassVar, Protocol
from unittest.mock import AsyncMock

import pytest
from mobilerun_core import AsyncDevice
from mobilerun_core.domains import Credential, Mailbox
from mobilerun_core.testing import FakeCredential, FakeCredentials, FakeMailbox, FakeMailboxes
from native_core import FOCUSED_FIELD, local_payload, phone_state, real_observation

from mobilerun_functions import NotAvailableError
from mobilerun_functions._internal.runtime.bindings import bind, bind_collection
from mobilerun_functions._internal.runtime.common import LoopOwner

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
    loops: list[asyncio.AbstractEventLoop]

    async def messages(self):
        self.loops.append(asyncio.get_running_loop())
        return await super().messages()


class UncheckedCredential(FakeCredential):
    """Like a cloud credential: the owner, not the credential, decides on the foreground app."""

    async def type_field(self, device, field):
        self.typed.append((self.package, self.name, field))


class LoopCredential(FakeCredential):
    loops: list[asyncio.AbstractEventLoop]

    async def type_field(self, device, field):
        self.loops.append(asyncio.get_running_loop())
        await super().type_field(device, field)


def device_showing(package: str) -> AsyncMock:
    device = AsyncMock(spec=AsyncDevice)
    device.observe.return_value = real_observation(
        local_payload(phone_state(package=package), FOCUSED_FIELD)
    )
    return device


def test_a_bound_mailbox_call_runs_on_the_owner_loop_and_properties_read_through(runner_loop):
    mailbox = LoopMailbox("a@example.test", id="mailbox-1")
    mailbox.loops = []
    bound = bind(mailbox, LoopOwner(runner_loop))

    assert asyncio.run(bound.messages()) == []

    assert mailbox.loops == [runner_loop]
    assert (bound.id, bound.address, bound.kind) == ("mailbox-1", "a@example.test", "mailbox")


def test_a_bound_credential_call_runs_on_the_owner_loop_and_the_slot_package_reads_through(
    runner_loop,
):
    login = LoopCredential("com.example", "work", ["password"], id="login-1")
    login.loops = []
    device = device_showing("com.example")
    bound = bind(login, LoopOwner(runner_loop), package="com.example", run_device=device)

    asyncio.run(bound.type_field(device, "password"))

    assert login.loops == [runner_loop]
    assert (bound.id, bound.name, bound.fields, bound.package) == (
        "login-1", "work", ("password",), "com.example",
    )


def test_a_collection_get_returns_a_bound_resource_and_list_runs_on_the_owner_loop(runner_loop):
    mailbox = LoopMailbox("a@example.test", id="mailbox-1")
    mailbox.loops = []
    boxes = bind_collection(FakeMailboxes(mailbox), Mailbox.kind, LoopOwner(runner_loop))

    async def use():
        rows = await boxes.list()
        opened = await boxes.get("mailbox-1")
        await opened.messages()
        return rows, opened

    rows, opened = asyncio.run(use())

    assert [(row.id, row.address) for row in rows] == [("mailbox-1", "a@example.test")]
    assert mailbox.loops == [runner_loop]
    assert opened is not mailbox and opened.id == "mailbox-1"


def test_a_credential_types_only_while_the_slot_package_is_in_the_foreground(runner_loop):
    login = UncheckedCredential("com.example", "work", ["password"])
    owner = LoopOwner(runner_loop)
    elsewhere, shown = device_showing("com.other"), device_showing("com.example")

    async def type_into(device):
        bound = bind(login, owner, package="com.example", run_device=device)
        await bound.type_field(device, "password")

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
        asyncio.run(bound.type_field(other, "password"))
    assert login.typed == []


def test_a_credentials_collection_opens_only_ids_the_owner_lists_for_its_package(runner_loop):
    mine_id = "94805d07-f463-4a2d-b84d-bc4563049fe4"
    theirs_id = "7a6b5c4d-3e2f-4a10-9b8c-7d6e5f4a3b2c"
    mine = FakeCredential("com.example", "work", ["password"], id=mine_id)
    theirs = FakeCredential("com.other", "work", ["password"], id=theirs_id)
    store = bind_collection(
        FakeCredentials([mine, theirs]), Credential.kind, LoopOwner(runner_loop),
        package="com.example",
    )

    async def use():
        opened = await store.get(mine_id.upper())
        with pytest.raises(NotAvailableError, match="credential not found"):
            await store.get(theirs_id)
        return opened

    assert asyncio.run(use()).id == mine_id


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
    counter = LocalCounter()
    bound = bind(counter, LoopOwner(runner_loop))

    assert asyncio.run(bound.bump(by=3)) == 3

    assert counter.loops == [runner_loop]
    assert (bound.id, bound.label, bound.kind) == ("counter-1", "clicks", "counter")
