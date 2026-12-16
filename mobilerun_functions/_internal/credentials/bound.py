"""Core credentials bound to one package and to the run's device, on the runner loop."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Self

from mobilerun_core.domains import Credential, ResourceNotFound, ResourceRef
from mobilerun_core.domains import CredentialInfo as CoreCredentialInfo
from mobilerun_core.domains import Credentials as CoreCredentials
from mobilerun_core.domains.credentials.typed_credential import (
    FOREGROUND_OTHER,
    FOREGROUND_UNKNOWN,
    REJECTED,
)
from mobilerun_core.errors.input import SecretInputRejected
from mobilerun_core.errors.local import LocalValidationError
from mobilerun_core.errors.resources import CredentialFieldMissing
from mobilerun_core.utils.cloud.resource_id import canonical_uuid

from ..api.errors import NotAvailableError
from ..common import NOT_THE_RUN_DEVICE, LoopOwner
from .port import CredentialInfo

if TYPE_CHECKING:
    from mobilerun_core import AsyncDevice

NOT_FOUND = "credential not found for the declared package"


class BoundCredential(Credential):
    """One credential of the bound package; it types only into the run's device, and only
    while the slot's declared package is in the foreground."""

    def __init__(
        self,
        credential: Credential,
        owner: LoopOwner,
        run_device: AsyncDevice | None,
        package: str,
    ) -> None:
        self._credential = credential
        self._owner = owner
        self._run_device = run_device
        self._slot_package = package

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
    def fields(self) -> list[str]:  # type: ignore[override, unused-ignore]  # core-gap: fields: Sequence[str]
        return list(self._credential.fields)

    def ref(self) -> ResourceRef[Self]:
        return self._credential.ref()  # type: ignore[return-value]

    async def type_field(self, device: AsyncDevice, field: str) -> None:
        if device is None or device is not self._run_device:
            raise NotAvailableError("credentials", NOT_THE_RUN_DEVICE)
        refusal = None
        try:
            await self._owner.run(self._type(device, field))
        except (SecretInputRejected, CredentialFieldMissing) as exc:
            refusal = str(exc)
        if refusal is not None:  # raised outside the handler: no handled exception stays attached
            raise NotAvailableError("credentials", refusal)

    async def _type(self, device: AsyncDevice, field: str) -> None:
        """Gate on the slot's package first; then core's owner-checked typing runs."""
        foreground = await self._foreground(device)
        if foreground is None:
            raise NotAvailableError("credentials", FOREGROUND_UNKNOWN)
        if foreground != self._slot_package:
            raise NotAvailableError("credentials", FOREGROUND_OTHER)
        await self._credential.type_field(device, field)

    @staticmethod
    async def _foreground(device: AsyncDevice) -> str | None:
        """The foreground package; a driver failure is a fixed refusal, never its message."""
        try:
            observation = await device.observe(screenshot=False)
        except Exception:  # noqa: BLE001 - the driver's message may carry a secret.
            observation = None
        if observation is None:
            raise NotAvailableError("credentials", REJECTED)
        phone_state = observation.phone_state
        return phone_state.package_name if phone_state is not None else None


class BoundCredentials:
    """The credentials of one package, listed by name and opened by name or id."""

    def __init__(
        self,
        package: str,
        credentials: CoreCredentials,
        owner: LoopOwner,
        run_device: AsyncDevice | None,
        *,
        local: bool = False,
    ) -> None:
        self.package = package
        self._credentials = credentials
        self._owner = owner
        self._run_device = run_device
        self._local = local
        self._listing: Sequence[CoreCredentialInfo] | None = None

    async def list(self) -> list[CredentialInfo]:
        self._listing = None
        return [CredentialInfo(row.name, list(row.fields)) for row in await self._rows()]

    async def get(self, name: str) -> BoundCredential:
        for row in await self._rows():
            if row.name == name:
                return await self._open(row.id)
        raise NotAvailableError("credentials", NOT_FOUND)

    async def get_by_id(self, id: str) -> BoundCredential:
        """Open the credential with this id if the package listing of its owner includes it."""
        wanted = self._identity(id)
        if all(self._identity(row.id) != wanted for row in await self._rows()):
            raise NotAvailableError("credentials", NOT_FOUND)
        return await self._open(id)

    def _identity(self, id: str) -> str | None:
        """Local ids are exact `package/name`; cloud ids are UUIDs compared as UUIDs."""
        if self._local:
            return id
        try:
            return canonical_uuid(id, "credential")
        except ValueError:
            return None

    async def _open(self, id: str) -> BoundCredential:
        try:
            credential = await self._owner.run(self._credentials.get(id))
        except ResourceNotFound:
            raise NotAvailableError("credentials", NOT_FOUND) from None
        except LocalValidationError as exc:
            raise NotAvailableError("credentials", str(exc)) from None
        if self._local and credential.package != self.package:
            raise NotAvailableError("credentials", NOT_FOUND)
        return BoundCredential(credential, self._owner, self._run_device, self.package)

    async def _rows(self) -> Sequence[CoreCredentialInfo]:
        if self._listing is None:
            try:
                self._listing = await self._owner.run(
                    self._credentials.list(package=self.package)
                )
            except LocalValidationError as exc:
                raise NotAvailableError("credentials", str(exc)) from None
        return self._listing
