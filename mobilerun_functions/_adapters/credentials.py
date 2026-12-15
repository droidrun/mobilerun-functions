"""Credential metadata and direct typing; secret values never cross the interface."""

from __future__ import annotations

import asyncio
import builtins
import logging
import os
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from ..bindings import CredentialInfo
from ..errors import NotAvailableError
from .owner import LoopOwner
from .tasks import _path

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

# SDK debug logs include request bodies; the typed value must never reach them.
SDK_LOGGERS = ("mobilerun_sdk", "mobilerun_core_local", "async_adbutils", "httpx", "httpcore")


@dataclass(repr=False)
class FileEntry:
    package: str
    name: str
    fields: dict[str, str] = field(repr=False)


REJECTED = "device rejected credential input"
PACKAGE_PATH = "/credentials/packages/{package}"


class CredentialsAdapter:
    """A package-scoped source. Keep metadata only, even for a local file."""

    def __init__(
        self, package: str, client: Any, owner: LoopOwner, path: str | None = None,
    ) -> None:
        self.package = package
        self._client = client
        self._owner = owner
        self.path = path
        self.run_device: AsyncDevice | None = None

    async def _entries(self) -> list[FileEntry]:
        assert self.path is not None
        entries = await asyncio.to_thread(read_file, self.path)
        return [entry for entry in entries if entry.package == self.package]

    async def _package(self, **params: str) -> list[dict[str, Any]]:
        path = _path(PACKAGE_PATH, member="credentials", what="package", package=self.package)
        response = await self._owner.run(
            self._client.get(path, cast_to=object, options={"params": params})
        )
        rows: list[dict[str, Any]] = response["data"]
        return rows

    async def _metadata(self, name: str | None = None) -> list[CredentialInfo]:
        if self.path is not None:
            entries = await self._entries()
            return [CredentialInfo(item.name, list(item.fields)) for item in entries]
        params = {"values": "false"}
        if name is not None:
            params["credentialName"] = name
        rows = await self._package(**params)
        return [
            CredentialInfo(row["credentialName"], [f["fieldType"] for f in row["fields"]])
            for row in rows
        ]

    async def list(self) -> list[CredentialInfo]:
        return await self._metadata()

    async def get(self, name: str) -> CredentialAdapter:
        return self.select(name, await self._metadata(name))

    def select(self, name: str, entries: builtins.list[CredentialInfo]) -> CredentialAdapter:
        for entry in entries:
            if entry.name == name:
                return CredentialAdapter(self, name, entry.fields)
        raise NotAvailableError("credentials", "credential not found for the declared package")

    async def _value(self, name: str, field: str) -> str:
        if self.path is not None:
            entry = next(item for item in await self._entries() if item.name == name)
            return entry.fields[field]
        (row,) = await self._package(credentialName=name, fieldType=field)
        (item,) = row["fields"]
        matches = row["credentialName"] == name and item["fieldType"] == field
        if not matches:
            raise ValueError("unexpected credential field")
        value: str = item["value"]
        return value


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
            value = await self._store._value(self.name, field)
        except Exception:
            return "credential field could not be read"
        secret = Secret(value)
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


def read_file(path: str) -> list[FileEntry]:
    import yaml

    try:
        fd = os.open(Path(path).expanduser(), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) & 0o077:
                raise NotAvailableError("credentials", "credentials file must have mode 600")
            data = yaml.safe_load(stream) or {}
        return _normalize(data)
    except NotAvailableError:
        raise
    except Exception:
        raise NotAvailableError("credentials", "cannot read credentials file") from None


def _normalize(data: Any) -> list[FileEntry]:
    if not isinstance(data, dict):
        raise NotAvailableError("credentials", "credentials file must contain a mapping")
    result: list[FileEntry] = []
    for package, names in data.items():
        valid_package = isinstance(package, str) and isinstance(names, dict)
        if not valid_package:
            raise NotAvailableError(
                "credentials",
                "use package: {credential_name: {field: value}} in the credentials file",
            )
        for name, fields in names.items():
            valid = (
                isinstance(name, str)
                and isinstance(fields, dict)
                and all(isinstance(k, str) and isinstance(v, str) for k, v in fields.items())
            )
            if not valid:
                raise NotAvailableError("credentials", "invalid credentials file format")
            result.append(FileEntry(package, name, fields))
    return result
