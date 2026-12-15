"""Resolve declarations from the captured environment before calling main."""

from __future__ import annotations

import asyncio
import sys
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ._adapters.ai import AIAdapter, ai_base_url
from ._adapters.credentials import CredentialsAdapter
from ._adapters.owner import LoopOwner
from ._adapters.resources import MailboxesAdapter, ProxyAdapter
from ._adapters.tasks import CloudTasks, RunTasks
from ._connection import Connection
from ._declarations import SINGULAR, is_device
from .bindings import AI, Credentials, Mailbox, Mailboxes, Proxy, Tasks
from .context import Context, DeviceTarget, RunInfo
from .device import connect_device
from .entry import EntryPoint
from .errors import NotAvailableError

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

LOCAL_TASKS_REASON = "needs --cloud"


async def call_bound(
    entry: EntryPoint,
    model_input: BaseModel,
    ctx: Context,
    connection: Connection,
    bindings: dict[str, Any],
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
    bindings: dict[str, Any],
    stack: AsyncExitStack,
) -> None:
    _check_local(entry, ctx, connection)
    owner = LoopOwner(asyncio.get_running_loop())
    client: Any = None
    device = None
    stores: list[CredentialsAdapter] = []
    provided = ctx._provided
    for item in entry.bindings:
        if item.name in provided or item.interface not in SINGULAR:
            continue
        if item.name not in bindings:
            ref = "MAILBOX_ID" if item.interface is Mailbox else "ACCOUNT_NAME"
            if item.many:
                ref = f"[{ref}]"
            raise NotAvailableError(item.name, f"add '{item.name}: {ref}' to --bindings-file")
    for item in entry.bindings:
        member = item.name
        if member in provided:  # given explicitly: no adapter is resolved for it
            if is_device(item.interface):
                device = getattr(ctx, member)
            continue
        package = item.options.package
        selection: Any = bindings.get(member)
        local = isinstance(selection, dict)
        if item.many and selection == []:
            setattr(ctx, member, [])
            continue
        try:
            remote_resource = item.interface in (Mailbox, Mailboxes, Proxy, Tasks)
            remote_credentials = package is not None and not local
            needs_client = client is None and (remote_resource or remote_credentials)
            if needs_client:
                base_url, api_key = connection.require_cloud(member)
                from mobilerun_sdk import AsyncMobilerun

                client = await stack.enter_async_context(
                    AsyncMobilerun(api_key=api_key, base_url=base_url)
                )
            if package is not None:
                path = selection["file"] if local else None
                store = CredentialsAdapter(package, client, owner, path)
                stores.append(store)
                collection = item.interface is Credentials
                if collection:
                    if local:
                        await store.list()  # Validate the private file before main.
                    setattr(ctx, member, store)
                    continue
                if local:
                    selection = selection[item.account_key]
                if item.many:
                    entries = await store.list()
                    value: Any = [store.select(name, entries) for name in selection]
                else:
                    value = await store.get(selection)
            elif item.interface in (Mailbox, Mailboxes):
                mailboxes = MailboxesAdapter(client, owner)
                if item.interface is Mailboxes:
                    value = mailboxes
                elif item.many:
                    value = [await mailboxes.get(id) for id in selection]
                else:
                    value = await mailboxes.get(selection)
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
