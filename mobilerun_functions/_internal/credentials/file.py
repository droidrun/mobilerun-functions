from __future__ import annotations

import asyncio
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..api.errors import NotAvailableError
from .port import CredentialInfo


class FileEntries(dict[str, dict[str, str]]):
    def __repr__(self) -> str:
        return "<credential entries>"


def read_file(path: Path, package: str) -> FileEntries:
    import yaml

    try:
        fd = os.open(Path(path).expanduser(), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) & 0o077:
                raise NotAvailableError("credentials", "credentials file must have mode 600")
            data = yaml.safe_load(stream) or {}
        return _normalize(data, package)
    except NotAvailableError:
        raise
    except Exception:
        raise NotAvailableError("credentials", "cannot read credentials file") from None


def _normalize(data: Any, declared_package: str) -> FileEntries:
    if not isinstance(data, dict):
        raise NotAvailableError("credentials", "credentials file must contain a mapping")
    for package, names in data.items():
        valid_package = isinstance(package, str) and isinstance(names, dict)
        if not valid_package:
            raise NotAvailableError(
                "credentials",
                "use package: {credential_name: {field: value}} in the credentials file",
            )
        for name, fields in names.items():
            valid = isinstance(name, str) and isinstance(fields, dict) and all(
                isinstance(k, str) and isinstance(v, str) for k, v in fields.items()
            )
            if not valid:
                raise NotAvailableError("credentials", "invalid credentials file format")
    return FileEntries(data.get(declared_package, {}))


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
