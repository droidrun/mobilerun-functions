"""The supported import surface and package layout are explicit."""

from pathlib import Path

import pytest

import mobilerun_functions
import mobilerun_functions.testing

ROOT_EXPORTS = [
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

TESTING_EXPORTS = [
    "FakeAI",
    "FakeCredential",
    "FakeCredentials",
    "FakeDevice",
    "FakeDevices",
    "FakeMailbox",
    "FakeProxy",
    "FakeTasks",
    "RunnerFault",
    "input_schema",
    "output_schema",
    "run_script",
]


@pytest.mark.parametrize("module, expected", [
    (mobilerun_functions, ROOT_EXPORTS),
    (mobilerun_functions.testing, TESTING_EXPORTS),
], ids=["root", "testing"])
def test_public_exports_are_frozen_and_resolve(module, expected):
    assert module.__all__ == expected
    for name in module.__all__:
        getattr(module, name)


def test_top_level_package_layout():
    package = Path(mobilerun_functions.__file__).parent
    assert {item.name for item in package.iterdir() if item.name != "__pycache__"} == {
        "__init__.py", "__main__.py", "testing.py", "_version.py", "py.typed", "_internal",
    }
