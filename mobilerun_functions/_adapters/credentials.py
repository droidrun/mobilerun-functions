"""Credential metadata and direct typing; secret values never cross the interface."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

from ..bindings import CredentialInfo
from ..errors import NotAvailableError
from .credentials_file import read_file
from .owner import LoopOwner, api_path

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

# SDK debug logs include request bodies; the typed value must never reach them.
SDK_LOGGERS = ("mobilerun_sdk", "mobilerun_core_local", "async_adbutils", "httpx", "httpcore")
REJECTED = "device rejected credential input"
PACKAGE_PATH = "/credentials/packages/{package}"


@dataclass(repr=False, eq=False)
class FileSource:
    package: str
    path: Path

    async def metadata(self, name: str | None = None) -> list[CredentialInfo]:
        entries = await asyncio.to_thread(read_file, self.path, self.package)
        return [CredentialInfo(name, list(fields)) for name, fields in entries.items()]

    async def value(self, name: str, field: str) -> str:
        entries = await asyncio.to_thread(read_file, self.path, self.package)
        return entries[name][field]


@dataclass(repr=False, eq=False)
class CloudSource:
    package: str
    _client: Any
    _owner: LoopOwner

    async def _package(self, **params: str) -> list[dict[str, Any]]:
        path = api_path(PACKAGE_PATH, member="credentials", what="package", package=self.package)
        response = await self._owner.run(
            self._client.get(path, cast_to=object, options={"params": params})
        )
        return cast(list[dict[str, Any]], response["data"])

    async def metadata(self, name: str | None = None) -> list[CredentialInfo]:
        params = {"values": "false"}
        if name is not None:
            params["credentialName"] = name
        rows = await self._package(**params)
        return [
            CredentialInfo(row["credentialName"], [f["fieldType"] for f in row["fields"]])
            for row in rows
        ]

    async def value(self, name: str, field: str) -> str:
        (row,) = await self._package(credentialName=name, fieldType=field)
        (item,) = row["fields"]
        matches = row["credentialName"] == name and item["fieldType"] == field
        if not matches:
            raise ValueError("unexpected credential field")
        return cast(str, item["value"])


@dataclass(eq=False, repr=False)
class CredentialsAdapter:
    """A package-scoped source. Keep metadata only, even for a local file."""

    package: str
    _source: FileSource | CloudSource
    run_device: AsyncDevice | None = None

    async def list(self) -> list[CredentialInfo]:
        return await self._source.metadata()

    async def get(self, name: str) -> CredentialAdapter:
        for entry in await self._source.metadata(name):
            if entry.name == name:
                return CredentialAdapter(self, name, entry.fields)
        raise NotAvailableError("credentials", "credential not found for the declared package")


class CredentialAdapter:
    def __init__(self, store: CredentialsAdapter, name: str, fields: list[str]) -> None:
        self._store = store
        self._name = name
        self._fields = fields

    @property
    def package(self) -> str:
        return self._store.package

    @property
    def name(self) -> str:
        return self._name

    @property
    def fields(self) -> list[str]:
        return self._fields.copy()

    async def type_field(self, device: AsyncDevice, field: str) -> None:
        from mobilerun_core import FocusUnknown, NoFocusedInput

        is_run_device = device is not None and device is self._store.run_device
        if not is_run_device:
            raise NotAvailableError("credentials", "device is not the run's device")
        if field not in self._fields:
            raise NotAvailableError("credentials", "credential field not found for this account")

        try:
            with _sdk_logs_at_least_info():
                refusal = await self._foreground_error(device)
                if refusal is None:
                    refusal = await self._fetch_and_type(device, field)
        except (NoFocusedInput, FocusUnknown):
            _raise_safe("no text field is focused; tap the field before typing a credential")
        except Exception:
            _raise_safe(REJECTED)
        if refusal is not None:
            _raise_safe(refusal)

    async def _fetch_and_type(self, device: AsyncDevice, field: str) -> str | None:
        """Keep the secret out of the frame that raises the public error."""
        from mobilerun_core import Secret

        try:
            value = await self._store._source.value(self.name, field)
        except Exception:
            return "credential field could not be read"
        secret = Secret(value)
        # The foreground app can change between the first check and the value read.
        refusal = await self._foreground_error(device)
        if refusal is not None:
            return refusal
        await device.type_secret(secret)
        return None

    async def _foreground_error(self, device: AsyncDevice) -> str | None:
        observation = await device.observe(screenshot=False)
        phone_state = observation.phone_state
        foreground = phone_state.package_name if phone_state is not None else None
        if foreground is None:
            return "the foreground app is unknown; credentials are not typed"
        if foreground != self.package:
            return "the bound package is not in the foreground; open it first"
        return None


def _raise_safe(message: str) -> NoReturn:
    """Raise a fixed error that keeps neither the cause nor the handled exception."""
    failure = NotAvailableError("credentials", message)
    try:
        raise failure from None
    finally:
        failure.__context__ = None


# Logger levels are process-wide. Only the last overlapping call restores them.
_log_lock = threading.Lock()
_active_guards = 0
_saved_levels: dict[logging.Logger, int] = {}


@contextmanager
def _sdk_logs_at_least_info() -> Iterator[None]:
    global _active_guards
    with _log_lock:
        if not _active_guards:
            for name in SDK_LOGGERS:
                logger = logging.getLogger(name)
                _saved_levels[logger] = logger.level
                logger.setLevel(max(logging.INFO, logger.getEffectiveLevel()))
        _active_guards += 1
    try:
        yield
    finally:
        with _log_lock:
            _active_guards -= 1
            if not _active_guards:
                for logger, original in _saved_levels.items():
                    logger.setLevel(original)
                _saved_levels.clear()
