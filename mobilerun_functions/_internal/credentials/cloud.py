from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from ..common import LoopOwner, api_path
from .port import CredentialInfo

PACKAGE_PATH = "/credentials/packages/{package}"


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
