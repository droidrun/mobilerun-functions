"""Resolve declarations from the captured environment before calling main."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel

from ._adapters.ai import AIAdapter, ai_base_url
from ._adapters.credentials import CloudSource, CredentialsAdapter, FileSource
from ._adapters.owner import LoopOwner
from ._adapters.resources import MailboxesAdapter, ProxyAdapter
from ._adapters.tasks import CloudTasks, RunTasks
from ._bindings_file import Selection, check_bound
from ._connection import Connection
from ._declarations import MAILBOX_KINDS, SINGULAR, is_device
from .bindings import AI, Proxy, Tasks
from .context import Context, DeviceTarget, RunInfo
from .device import connect_device
from .entry import EntryPoint
from .errors import NotAvailableError

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

T = TypeVar("T")

LOCAL_TASKS_REASON = "needs --cloud"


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
    stores: list[CredentialsAdapter] = []
    provided = ctx._provided
    check_bound(entry, provided, bindings)
    for item in entry.bindings:
        member = item.name
        if member in provided:  # given explicitly: no adapter is resolved for it
            if is_device(item.interface):
                device = getattr(ctx, member)
            continue
        package = item.options.package
        selection = bindings.get(member, Selection([]))
        empty_list = item.many and not selection.refs
        empty_remote_list = empty_list and selection.file is None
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
                source: FileSource | CloudSource = (
                    FileSource(package, selection.file) if selection.file
                    else CloudSource(package, client, owner)
                )
                store = CredentialsAdapter(package, source)
                stores.append(store)
                value: Any = store
                if empty_list:
                    await store.list()
            elif item.interface in MAILBOX_KINDS:
                value = MailboxesAdapter(client, owner)
            elif item.interface is Proxy:
                device_id = ctx.run.device_id
                assert device_id is not None
                value = ProxyAdapter(client, device_id)
            elif item.interface is Tasks:
                continue  # Built below: it needs the device binding.
            elif item.interface is AI:
                base_url, api_key = connection.require_cloud(member)
                value = AIAdapter(ai_base_url(base_url), api_key)
            else:
                device = await _device(stack, ctx, connection)
                value = device
            if item.interface in SINGULAR:
                value = await _pick(value.get, selection, item.many)
            setattr(ctx, item.name, value)
        except NotAvailableError as exc:
            reason = str(exc).removeprefix(f"ctx.{exc.member} ")
            raise NotAvailableError(member, reason) from None
        except ImportError:
            raise NotAvailableError(member, "install mobilerun-functions[device]") from None
        except Exception as exc:
            raise NotAvailableError(member, _resolution_reason(exc, package is not None)) from None
    for item in entry.bindings:
        if item.name in provided:
            continue
        if item.interface is Tasks:
            assert device is not None
            setattr(ctx, item.name, _tasks(client, device, ctx.run, connection))
    for store in stores:
        store.run_device = device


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
    return CloudTasks(client, device)


def _cloud_device(run: RunInfo, connection: Connection) -> bool:
    return connection.cloud or run.device_target == "cloud"


async def _device(
    stack: AsyncExitStack, ctx: Context, connection: Connection
) -> AsyncDevice:
    run = ctx.run
    target: DeviceTarget = "cloud" if _cloud_device(run, connection) else "local"
    return await connect_device(
        stack, run.device_id, target=target, platform=run.device_platform,
        url=run.device_url, connection=(connection.base_url, connection.api_key),
    )


def _resolution_reason(exc: Exception, reading_credentials: bool) -> str:
    status_error = getattr(sys.modules.get("mobilerun_sdk"), "APIStatusError", ())
    if isinstance(exc, status_error):
        return f"API returned {getattr(exc, 'status_code', None)}"
    if reading_credentials:
        return "binding could not be resolved"
    return type(exc).__name__


async def _pick(
    get: Callable[[str], Awaitable[T]], selection: Selection, many: bool
) -> T | list[T]:
    if many:
        return [await get(ref) for ref in selection.refs]
    return await get(selection.refs[0])
