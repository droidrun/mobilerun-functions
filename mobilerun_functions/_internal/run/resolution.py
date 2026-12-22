"""Resolve declarations from the captured environment before calling main."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

import mobilerun_core as core
from mobilerun_core import CloudLifecycleError
from mobilerun_core.domains import (
    Credential,
    Credentials,
    FileCredentials,
    Mailbox,
    PhoneNumber,
    PhoneNumbers,
    Proxies,
    Proxy,
    ResourceNotFound,
    Tasks,
    ref,
)
from mobilerun_core.domains.cloud import APIStatusError, NotFoundError
from mobilerun_core.errors import CloudRequestError
from mobilerun_core.utils import quiet_logs
from pydantic import BaseModel

from ..ai import AI, AIAdapter, ai_base_url
from ..api.context import Context, DeviceTarget, RunInfo
from ..api.errors import NotAvailableError
from ..bindings import BoundCollection, bind, bind_collection
from ..common import LoopOwner
from ..connection import Connection
from ..device import connect_device, open_cloud_client
from ..devices import Devices
from ..script.declarations import LOCAL_DOMAINS, MAILBOX_KINDS, is_device
from ..script.entry import EntryPoint
from ..tasks import RunTasks
from .bindings_file import Selection, check_bound

if TYPE_CHECKING:
    from mobilerun_core import Device
    from mobilerun_core.domains.cloud import CloudClient

LOCAL_TASKS_REASON = "needs --cloud"
NOT_FOUND_REASON = "not found"


async def call_bound(
    entry: EntryPoint,
    model_input: BaseModel,
    ctx: Context,
    connection: Connection,
    bindings: dict[str, Selection],
) -> Any:
    async with AsyncExitStack() as stack:
        await _resolve(entry, ctx, connection, bindings, stack)
        if entry.is_async:
            return await entry.func(model_input, ctx)
        return await asyncio.to_thread(entry.func, model_input, ctx)


async def _resolve(
    entry: EntryPoint,
    ctx: Context,
    connection: Connection,
    bindings: dict[str, Selection],
    stack: AsyncExitStack,
) -> None:
    _check_local(entry, ctx, connection)
    owner = LoopOwner(asyncio.get_running_loop())
    client: CloudClient | None = None
    device = None
    provided = ctx._provided
    check_bound(entry, provided, bindings, hosted=connection.hosted)
    resolved: dict[tuple[type, str | None, str], Any] = {}
    devices = [item for item in entry.bindings if is_device(item.interface)]
    others = [item for item in entry.bindings if not is_device(item.interface)]
    for item in (*devices, *others):
        member = item.name
        if member in provided:  # given explicitly: no adapter is resolved for it
            if is_device(item.interface):
                device = getattr(ctx, member)
            continue
        package = item.options.package
        selection = bindings.get(member, Selection([]))
        empty_remote_list = item.many and not selection.ids and selection.file is None
        if empty_remote_list:
            setattr(ctx, member, [])
            continue
        try:
            remote_resource = item.interface in (*MAILBOX_KINDS, *LOCAL_DOMAINS, Devices, Tasks)
            remote_credentials = package is not None and selection.file is None
            remote_device = (
                is_device(item.interface) and ctx.run.device_id
                and _cloud_device(ctx.run, connection)
            )
            if client is None and (remote_resource or remote_credentials or remote_device):
                client = await open_cloud_client(stack, connection, member)
            if package is not None:
                source: Credentials
                if selection.file is not None:
                    source = FileCredentials(selection.file)
                else:
                    source = core.Credentials(client=client)
                store = bind_collection(
                    source, Credential, owner, package=package, run_device=device,
                    local=selection.file is not None,
                )
                value: Any = store
                if item.many and not selection.ids:
                    # Even an empty local list validates its credentials file.
                    [row async for row in store.list()]
            elif item.interface in MAILBOX_KINDS:
                value = bind_collection(core.Mailboxes(client=client), Mailbox, owner)
            elif item.interface in (Proxy, Proxies):
                value = bind_collection(core.Proxies(client=client), Proxy, owner)
            elif item.interface in (PhoneNumber, PhoneNumbers):
                value = bind_collection(core.PhoneNumbers(client=client), PhoneNumber, owner)
            elif item.interface is Devices:
                assert client is not None
                value = Devices(client, stack)
            elif item.interface is Tasks:
                assert device is not None
                value = _tasks(client, device, ctx.run, connection, owner=owner, stack=stack)
            elif item.interface is AI:
                base_url, api_key = connection.require_cloud(member)
                value = AIAdapter(ai_base_url(base_url), api_key)
            else:
                device = await _device(stack, ctx, connection, client)
                value = device
            if selection.selector is not None:
                key = (item.interface, package, selection.selector)
                if key not in resolved:
                    with quiet_logs():
                        resolved[key] = await _named(value, selection.selector, member)
                value = resolved[key]
            elif item.singular:
                value = await _pick(value, selection, item.many)
            setattr(ctx, item.name, value)
        except NotAvailableError as exc:
            raise NotAvailableError(member, exc.reason) from None
        except ImportError:
            raise NotAvailableError(member, "install mobilerun-functions[device]") from None
        except Exception as exc:
            raise NotAvailableError(member, _resolution_reason(exc, package is not None)) from None


def _check_local(entry: EntryPoint, ctx: Context, connection: Connection) -> None:
    """Refuse a binding the run cannot satisfy before any remote call, whatever the order."""
    for item in entry.bindings:
        name = item.name
        if connection.hosted and item.interface in LOCAL_DOMAINS:
            raise NotAvailableError(name, "only available in local runs")
        if name in ctx._provided:
            continue
        if item.interface is Tasks and not connection.cloud:
            raise NotAvailableError(name, LOCAL_TASKS_REASON)


def _tasks(
    client: Any, device: Device, run: RunInfo, connection: Connection,
    *, owner: LoopOwner | None = None, stack: AsyncExitStack | None = None,
) -> Any:
    tasks = (
        RunTasks(client, device, run.run_id) if connection.platform else core.Tasks(client=client)
    )
    return bind(tasks, owner or LoopOwner(asyncio.get_running_loop()),
                run_device=device, stack=stack)


def _cloud_device(run: RunInfo, connection: Connection) -> bool:
    return connection.cloud or run.device_target == "cloud"


async def _device(
    stack: AsyncExitStack, ctx: Context, connection: Connection, client: CloudClient | None
) -> Device:
    run = ctx.run
    target: DeviceTarget = "cloud" if _cloud_device(run, connection) else "local"
    return await connect_device(
        stack, run.device_id, target=target, platform=run.device_platform,
        url=run.device_url, client=client,
    )


def _resolution_reason(exc: Exception, reading_credentials: bool) -> str:
    if isinstance(exc, (ResourceNotFound, NotFoundError)):
        return NOT_FOUND_REASON
    if isinstance(exc, (APIStatusError, CloudRequestError, CloudLifecycleError)):
        if exc.status_code is not None:
            return f"API returned {exc.status_code}"
    if reading_credentials:
        return "binding could not be resolved"
    return type(exc).__name__


async def _pick(collection: Any, selection: Selection, many: bool) -> Any:
    if many:
        return [await collection.get(id) for id in selection.ids]
    return await collection.get(selection.ids[0])


async def _named(collection: BoundCollection, selector: str, member: str) -> Any:
    """Use the package listing for both name selection and UUID admission."""
    package = collection.package_name
    match = None
    async for row in collection.list():
        name = row.info.label if package is None else row.info.credential_name
        if name != selector:
            continue
        if match is not None:
            raise NotAvailableError(member, "multiple matches")
        match = ref(row).id
    if match is None:
        raise NotAvailableError(member, NOT_FOUND_REASON)
    resource = await collection.get(match)
    if package is None:
        # The SDK handle echoes the requested ID. Check the returned metadata.
        data = resource.info.data
        valid = data.id == match and data.label == selector
    else:
        # Core already validates the returned UUID.
        valid = resource.package_name == package and resource.info.credential_name == selector
    if not valid:
        raise NotAvailableError(member, NOT_FOUND_REASON)
    return resource
