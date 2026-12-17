"""Resolve declarations from the captured environment before calling main."""

from __future__ import annotations

import asyncio
import sys
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

from mobilerun_core.domains import (
    CloudCredentials,
    CloudMailboxes,
    CloudTasks,
    FileCredentials,
    ResourceNotFound,
    Tasks,
)
from mobilerun_core.errors.cloud import CloudRequestError
from pydantic import BaseModel

from ...domains.credentials.bound import BoundCredentials
from ...domains.mailboxes.bound import LoopMailboxes
from ...domains.tasks.cloud import BoundTasks, RunTasks
from ..ai import AI, AIAdapter, ai_base_url
from ..api.context import Context, DeviceTarget, RunInfo
from ..api.errors import NotAvailableError
from ..common import LoopOwner
from ..device import connect_device
from ..proxy import Proxy, ProxyAdapter
from ..script.declarations import MAILBOX_KINDS, is_device
from ..script.entry import EntryPoint
from .bindings_file import Selection, SlotRef, check_bound
from .connection import Connection

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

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
    client: Any = None
    device = None
    provided = ctx._provided
    check_bound(entry, provided, bindings)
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
        empty_remote_list = item.many and not selection.refs and selection.file is None
        if empty_remote_list:
            setattr(ctx, member, [])
            continue
        try:
            remote_resource = item.interface in (*MAILBOX_KINDS, Proxy, Tasks)
            remote_credentials = package is not None and selection.file is None
            needs_client = client is None and (remote_resource or remote_credentials)
            if needs_client:
                base_url, api_key = connection.require_cloud(member)
                from mobilerun_sdk import AsyncMobilerun

                client = await stack.enter_async_context(
                    AsyncMobilerun(api_key=api_key, base_url=base_url)
                )
            if package is not None:
                source = (
                    FileCredentials(selection.file) if selection.file
                    else CloudCredentials(client=client)
                )
                store = BoundCredentials(
                    package, source, owner, device, local=selection.file is not None
                )
                value: Any = store
                if item.many and not selection.refs:
                    # Even an empty local list validates its credentials file.
                    await store.list()
            elif item.interface in MAILBOX_KINDS:
                value = LoopMailboxes(CloudMailboxes(client=client), owner)
            elif item.interface is Proxy:
                device_id = ctx.run.device_id
                assert device_id is not None
                value = ProxyAdapter(client, device_id)
            elif item.interface is Tasks:
                assert device is not None
                value = _tasks(client, device, ctx.run, connection)
            elif item.interface is AI:
                base_url, api_key = connection.require_cloud(member)
                value = AIAdapter(ai_base_url(base_url), api_key)
            else:
                device = await _device(stack, ctx, connection)
                value = device
            if item.singular:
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
    run = ctx.run
    for item in entry.bindings:
        name = item.name
        if name in ctx._provided:
            continue
        if item.interface is Tasks and not connection.cloud:
            raise NotAvailableError(name, LOCAL_TASKS_REASON)
        if item.interface is Proxy:
            if not _cloud_device(run, connection):
                raise NotAvailableError(
                    name, "needs a cloud device (use --cloud or --device-target cloud)"
                )
            if not run.device_id:
                raise NotAvailableError(name, "this run has no device")


def _tasks(client: Any, device: AsyncDevice, run: RunInfo, connection: Connection) -> Any:
    if connection.platform:
        return RunTasks(client, device, run.run_id)
    return BoundTasks(CloudTasks(client=client), device)


def _cloud_device(run: RunInfo, connection: Connection) -> bool:
    return connection.cloud or run.device_target == "cloud"


async def _device(
    stack: AsyncExitStack, ctx: Context, connection: Connection
) -> AsyncDevice:
    run = ctx.run
    target: DeviceTarget = "cloud" if _cloud_device(run, connection) else "local"
    return await connect_device(
        stack, run.device_id, target=target, platform=run.device_platform,
        url=run.device_url, connection=connection,
    )


def _status_code(exc: Exception) -> int | None:
    """The HTTP status of an SDK status error or of core's detached cloud error."""
    status_error = getattr(sys.modules.get("mobilerun_sdk"), "APIStatusError", ())
    if isinstance(exc, (status_error, CloudRequestError)):
        return getattr(exc, "status_code", None)
    return None


def _resolution_reason(exc: Exception, reading_credentials: bool) -> str:
    if isinstance(exc, ResourceNotFound):
        return NOT_FOUND_REASON
    status = _status_code(exc)
    if status is not None:
        return f"API returned {status}"
    if reading_credentials:
        return "binding could not be resolved"
    return type(exc).__name__


async def _open(collection: Any, ref: SlotRef) -> Any:
    """A name is opened with `get`, an id with `get_by_id`; one never falls back to the other."""
    if ref.by_id:
        return await collection.get_by_id(ref.value)
    return await collection.get(ref.value)


async def _pick(collection: Any, selection: Selection, many: bool) -> Any:
    if many:
        return [await _open(collection, ref) for ref in selection.refs]
    return await _open(collection, selection.refs[0])
