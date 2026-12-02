"""Exceptions and error constants of the script interface."""

from __future__ import annotations

import re
from typing import Any, ClassVar

from ._constants import ERROR_MESSAGE_MAX_CHARS as ERROR_MESSAGE_MAX_CHARS

# Codes the runner itself produces. A `ScriptError` cannot use them: the platform tells runner
# failures from script failures by code, and by exit code for `input_invalid`.
RESERVED_ERROR_CODES = (
    "script_error",
    "input_invalid",
    "output_invalid",
    "result_too_large",
    "state_too_large",
    "dataset_too_large",
    "cancelled",
)
ERROR_CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class ScriptError(Exception):
    """Raised by a script for a typed failure; the run ends with this code and message.

    The runner checks `code` when it builds the envelope: a code that does not match
    `^[a-z][a-z0-9_]{0,63}$` or is in `RESERVED_ERROR_CODES` is reported as `script_error`.
    """

    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class EntryPointError(Exception):
    """The script has no usable entry point (missing, duplicate or wrong signature)."""


class NoEntryPointError(EntryPointError):
    """The script defines no function marked with `@script`."""

    def __init__(self) -> None:
        super().__init__("no entry point: mark one function with @script")


class NotAvailableError(Exception):
    """A `Context` member the platform does not provide in this run."""

    def __init__(self, member: str, reason: str | None = None) -> None:
        detail = reason or "is not available in this SDK version"
        super().__init__(f"ctx.{member} {detail}")
        self.member = member


class DatasetTooLargeError(Exception):
    """`ctx.dataset.push` would take the dataset file over `DATASET_MAX_BYTES`."""


class DatasetItemInvalidError(Exception):
    """An item given to `ctx.dataset.push` does not match the dataset's item model.

    `details` lists field paths and error types only, never input values.
    """

    def __init__(self, message: str, details: list[dict[str, str]]) -> None:
        super().__init__(message)
        self.details: list[dict[str, Any]] = details


class RunOutputError(Exception):
    """The platform refused a `ctx.files` or `ctx.artifacts` call.

    `code` is the API's error code, so a code without its own subclass below still arrives
    here. `retry_after_seconds` is the API's hint for a refusal that may pass.
    """

    api_code: ClassVar[str | None] = None
    _by_api_code: ClassVar[dict[str, type[RunOutputError]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.api_code is not None:
            RunOutputError._by_api_code[cls.api_code] = cls

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds

    @classmethod
    def from_api(
        cls,
        code: str,
        message: str,
        status_code: int | None,
        retry_after_seconds: float | None,
    ) -> RunOutputError:
        error_type = cls._by_api_code.get(code, RunOutputError)
        return error_type(code, message, status_code, retry_after_seconds)


class RunNotFoundError(RunOutputError):
    """The run is unknown to the caller's key."""

    api_code = "run_not_found"


class RunNotActiveError(RunOutputError):
    """The run is over, stopping or past its deadline; nothing more can be added to it."""

    api_code = "run_not_active"


class RunFileNotFoundError(RunOutputError):
    """The file does not belong to this run."""

    api_code = "run_file_not_found"


class RunFileInvalidError(RunOutputError):
    """The file description or its bytes were refused."""

    api_code = "run_file_invalid"


class RunFilesLimitReachedError(RunOutputError):
    """The run already created its maximum number of files."""

    api_code = "run_files_limit_reached"


class StorageLimitReachedError(RunOutputError):
    """The organization has no storage left for this file."""

    api_code = "storage_limit_reached"


class PendingUploadsLimitError(RunOutputError):
    """Too many uploads are waiting for their bytes; retry later (`retry_after_seconds`)."""

    api_code = "pending_uploads_limit"


class UploadMismatchError(RunOutputError):
    """The stored bytes do not match the declared size."""

    api_code = "upload_mismatch"


class UploadUnavailableError(RunOutputError):
    """The platform cannot take file uploads for this run right now."""

    api_code = "run_file_upload_unavailable"


class IdempotencyKeyReusedError(RunOutputError):
    """The idempotency key was already used for an upload with other details."""

    api_code = "idempotency_key_reused"


class ArtifactFileNotFoundError(RunOutputError):
    """No file with this id exists for the run's owner."""

    api_code = "artifact_file_not_found"


class ArtifactFileNotReadyError(RunOutputError):
    """The file has not been confirmed yet."""

    api_code = "artifact_file_not_ready"


class ArtifactFileExpiredError(RunOutputError):
    """The file expired or was deleted."""

    api_code = "artifact_file_expired"


class ArtifactFileNotEligibleError(RunOutputError):
    """The platform does not allow this kind of file as an artifact."""

    api_code = "artifact_file_not_eligible"


class ArtifactLimitReachedError(RunOutputError):
    """The run already has its maximum number of artifacts."""

    api_code = "artifact_limit_reached"


class ArtifactKindConflictError(RunOutputError):
    """The file is already an artifact of this run with another kind."""

    api_code = "artifact_kind_conflict"


class FileUploadError(RunOutputError):
    """The bytes could not be stored at the address the platform gave.

    Call `ctx.files.upload` again with the same `idempotency_key` to try the same file again.
    """

    def __init__(
        self, message: str, status_code: int | None, idempotency_key: str
    ) -> None:
        super().__init__("file_upload_failed", message, status_code)
        self.idempotency_key = idempotency_key
