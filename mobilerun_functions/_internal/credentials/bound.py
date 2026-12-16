"""Core credentials bound to one package and to the run's device, on the runner loop."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, NoReturn

from mobilerun_core.domains import Credential, ResourceNotFound
from mobilerun_core.domains import CredentialInfo as CoreCredentialInfo
from mobilerun_core.domains import Credentials as CoreCredentials
from mobilerun_core.errors.input import SecretInputRejected
from mobilerun_core.errors.local import LocalValidationError

from ..api.errors import NotAvailableError
from ..common import LoopOwner
from .port import CredentialInfo

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

NOT_FOUND = "credential not found for the declared package"
NOT_THE_RUN_DEVICE = "device is not the run's device"
NO_SUCH_FIELD = "credential field not found for this account"


class BoundCredential(Credential):
    """One credential of the bound package; it types only into the run's device."""

    def __init__(
        self, credential: Credential, owner: LoopOwner, run_device: AsyncDevice | None
    ) -> None:
        self._credential = credential
        self._owner = owner
        self._run_device = run_device

    @property
    def id(self) -> str:
        return self._credential.id

    @property
    def package(self) -> str:
        return self._credential.package

    @property
    def name(self) -> str:
        return self._credential.name

    @property
    def fields(self) -> tuple[str, ...]:
        return self._credential.fields

    async def type_field(self, device: AsyncDevice, field: str) -> None:
        if device is None or device is not self._run_device:
            raise NotAvailableError("credentials", NOT_THE_RUN_DEVICE)
        if field not in self._credential.fields:
            raise NotAvailableError("credentials", NO_SUCH_FIELD)
        try:
            await self._owner.run(self._credential.type_field(device, field))
        except SecretInputRejected as exc:
            _raise_safe(str(exc))


def _raise_safe(message: str) -> NoReturn:
    """Raise a fixed error that keeps neither the cause nor the handled exception."""
    failure = NotAvailableError("credentials", message)
    try:
        raise failure from None
    finally:
        failure.__context__ = None


class BoundCredentials:
    """The credentials of one package, listed by name and opened by name or id."""

    def __init__(
        self,
        package: str,
        credentials: CoreCredentials,
        owner: LoopOwner,
        run_device: AsyncDevice | None,
    ) -> None:
        self.package = package
        self._credentials = credentials
        self._owner = owner
        self._run_device = run_device

    async def list(self) -> list[CredentialInfo]:
        return [CredentialInfo(row.name, list(row.fields)) for row in await self._rows()]

    async def get(self, name: str) -> BoundCredential:
        for row in await self._rows():
            if row.name == name:
                return await self._open(row.id)
        raise NotAvailableError("credentials", NOT_FOUND)

    async def get_by_id(self, id: str) -> BoundCredential:
        """Open the credential with this id if the package listing of its owner includes it."""
        listed = {row.id.casefold() for row in await self._rows()}
        if id.casefold() not in listed:
            raise NotAvailableError("credentials", NOT_FOUND)
        return await self._open(id)

    async def _open(self, id: str) -> BoundCredential:
        try:
            credential = await self._owner.run(self._credentials.get(id))
        except ResourceNotFound:
            raise NotAvailableError("credentials", NOT_FOUND) from None
        except LocalValidationError as exc:
            raise NotAvailableError("credentials", str(exc)) from None
        return BoundCredential(credential, self._owner, self._run_device)

    async def _rows(self) -> Sequence[CoreCredentialInfo]:
        try:
            return await self._owner.run(self._credentials.list(package=self.package))
        except LocalValidationError as exc:
            raise NotAvailableError("credentials", str(exc)) from None
