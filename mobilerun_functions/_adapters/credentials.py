"""Credential metadata and direct typing; secret values never cross the interface."""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from ..errors import NotAvailableError

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

# SDK debug logs include request bodies; the typed value must never reach them.
SDK_LOGGERS = ("mobilerun_sdk", "mobilerun_core_local", "async_adbutils", "httpx", "httpcore")


@dataclass(repr=False)
class Credential:
    package: str | None
    name: str
    fields: dict[str, str] = field(repr=False)


class CredentialsAdapter:
    """One declared package; entries of other packages never reach it.

    The guards stop a trusted script from typing into the wrong app or field when the device UI
    is hostile; they do not protect a secret from the script itself.
    """

    def __init__(self, credentials: list[Credential], package: str) -> None:
        self._package = package
        self.run_device: AsyncDevice | None = None  # Set once the run's device is bound.
        self._credentials = [item for item in credentials if item.package in (None, package)]
        if not self._credentials:
            raise NotAvailableError("credentials", "no credentials for the declared package")

    async def list(self) -> list[dict[str, Any]]:
        return [
            {"package": self._package, "name": item.name, "fields": list(item.fields)}
            for item in self._credentials
        ]

    async def type_field(self, device: AsyncDevice, field: str, *, name: str | None = None) -> None:
        is_run_device = self.run_device is not None and device is self.run_device
        if not is_run_device:
            raise NotAvailableError("credentials", "device is not the run's device")
        for item in self._credentials:
            matches = (name is None or item.name == name) and field in item.fields
            if not matches:
                continue
            await self._type(device, item.fields[field])
            return
        raise NotAvailableError("credentials", "credential field not found")

    async def _type(self, device: AsyncDevice, value: str) -> None:
        """Authorize the bound package, then type through Core's protected input."""
        from mobilerun_core import FocusUnknown, NoFocusedInput, Secret

        try:
            with _sdk_logs_at_least_info():
                observation = await device.observe(screenshot=False)
                phone_state = observation.phone_state
                package = phone_state.package_name if phone_state is not None else None
                self._require_foreground_package(package)
                # Core checks fresh editable focus and types without humanization.
                await device.type_secret(Secret(value))
        except NotAvailableError:
            raise
        except (NoFocusedInput, FocusUnknown):
            _raise_safe("no text field is focused; tap the field before typing a credential")
        except Exception:
            # Driver exceptions can include the typed text. Do not propagate them.
            _raise_safe("device rejected credential input")

    def _require_foreground_package(self, foreground: str | None) -> None:
        if foreground is None:
            raise NotAvailableError(
                "credentials", "the foreground app is unknown; credentials are not typed"
            )
        if foreground != self._package:
            raise NotAvailableError(
                "credentials", "the bound package is not in the foreground; open it first"
            )


def _raise_safe(message: str) -> NoReturn:
    """Raise a fixed error that keeps neither the cause nor the handled exception."""
    failure = NotAvailableError("credentials", message)
    try:
        raise failure from None
    finally:
        failure.__context__ = None


@contextmanager
def _sdk_logs_at_least_info() -> Iterator[None]:
    saved = [(logging.getLogger(name), logging.getLogger(name).level) for name in SDK_LOGGERS]
    try:
        for logger, _ in saved:
            logger.setLevel(max(logger.getEffectiveLevel(), logging.INFO))
        yield
    finally:
        for logger, level in saved:
            logger.setLevel(level)


def read_file(path: str) -> list[Credential]:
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


def _normalize(data: Any) -> list[Credential]:
    if not isinstance(data, dict):
        raise NotAvailableError("credentials", "credentials file must contain a mapping")
    result: list[Credential] = []
    for package, names in data.items():
        if isinstance(names, str):
            result.append(Credential(None, package, {"password": names}))
            continue
        if not isinstance(names, dict):
            raise NotAvailableError("credentials", "invalid credentials file format")
        for name, fields in names.items():
            valid = isinstance(fields, dict) and all(isinstance(v, str) for v in fields.values())
            if not valid:
                raise NotAvailableError("credentials", "invalid credentials file format")
            result.append(Credential(package, name, fields))
    return result


async def read_cloud(client: Any, package: str) -> list[Credential]:
    """Read one declared package; an org-wide list would put other packages' values in the run."""
    response = await client.credentials.packages.list(package)
    return [
        Credential(
            item.package_name, item.credential_name,
            {f.field_type: f.value for f in item.fields},
        )
        for item in response.data
        if item.package_name == package
    ]
