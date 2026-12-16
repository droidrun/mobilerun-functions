"""Script interface for Mobilerun routine scripts."""

from mobilerun_core.domains import (
    AsyncDevice,
    Credential,
    Devices,
    Mailbox,
    Mailboxes,
    MailboxInfo,
    Tasks,
)

from ._internal.ai import AI
from ._internal.api.binding import binding
from ._internal.api.context import Context, Log, RunInfo, State
from ._internal.api.errors import (
    RESERVED_ERROR_CODES,
    ArtifactFileExpiredError,
    ArtifactFileNotEligibleError,
    ArtifactFileNotFoundError,
    ArtifactFileNotReadyError,
    ArtifactLimitReachedError,
    DatasetItemInvalidError,
    DatasetTooLargeError,
    EntryPointError,
    FileUploadError,
    IdempotencyKeyReusedError,
    NotAvailableError,
    PendingUploadsLimitError,
    RunFileInvalidError,
    RunFileNotFoundError,
    RunFilesLimitReachedError,
    RunnerFault,
    RunNotActiveError,
    RunNotFoundError,
    RunOutputError,
    ScriptError,
    StorageLimitReachedError,
    UploadMismatchError,
    UploadUnavailableError,
)
from ._internal.api.results import ExecutionResult
from ._internal.api.schema import ALLOWED_FORMATS
from ._internal.constants import ERROR_MESSAGE_MAX_CHARS, RESULT_MAX_BYTES, STATE_MAX_BYTES
from ._internal.credentials.port import CredentialInfo, Credentials
from ._internal.files.dataset import DATASET_MAX_BYTES, Dataset, DatasetSink, key_field
from ._internal.files.local import LocalArtifacts, LocalFiles, RecordedUpload
from ._internal.files.port import ArtifactRef, File, RunArtifacts, RunFiles
from ._internal.proxy import Proxy
from ._internal.script.entry import script
from ._version import SDK_VERSION as __version__

__all__ = [
    "AI",
    "ALLOWED_FORMATS",
    "ArtifactFileExpiredError",
    "ArtifactFileNotEligibleError",
    "ArtifactFileNotFoundError",
    "ArtifactFileNotReadyError",
    "ArtifactLimitReachedError",
    "ArtifactRef",
    "AsyncDevice",
    "Context",
    "Credential",
    "CredentialInfo",
    "Credentials",
    "DATASET_MAX_BYTES",
    "Dataset",
    "DatasetItemInvalidError",
    "DatasetSink",
    "DatasetTooLargeError",
    "Devices",
    "ERROR_MESSAGE_MAX_CHARS",
    "EntryPointError",
    "ExecutionResult",
    "File",
    "FileUploadError",
    "IdempotencyKeyReusedError",
    "LocalArtifacts",
    "LocalFiles",
    "Log",
    "Mailbox",
    "MailboxInfo",
    "Mailboxes",
    "NotAvailableError",
    "PendingUploadsLimitError",
    "Proxy",
    "RESERVED_ERROR_CODES",
    "RESULT_MAX_BYTES",
    "RecordedUpload",
    "RunArtifacts",
    "RunFileInvalidError",
    "RunFileNotFoundError",
    "RunFiles",
    "RunFilesLimitReachedError",
    "RunInfo",
    "RunNotActiveError",
    "RunNotFoundError",
    "RunOutputError",
    "RunnerFault",
    "STATE_MAX_BYTES",
    "ScriptError",
    "State",
    "StorageLimitReachedError",
    "Tasks",
    "UploadMismatchError",
    "UploadUnavailableError",
    "__version__",
    "binding",
    "key_field",
    "script",
]
