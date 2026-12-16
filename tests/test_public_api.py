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
    "MailboxMessage",
    "Mailboxes",
    "NotAvailableError",
    "NotCloudResolvable",
    "PendingUploadsLimitError",
    "Proxy",
    "RESERVED_ERROR_CODES",
    "RESULT_MAX_BYTES",
    "RecordedUpload",
    "Resource",
    "ResourceRef",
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
    "FakeMailboxes",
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


def test_functions_reexports_the_core_domains_as_the_same_objects():
    import mobilerun_core
    import mobilerun_core.domains as domains
    import mobilerun_core.testing as core_testing

    for name in ("AsyncDevice", "Devices", "Mailbox", "Mailboxes", "MailboxInfo", "MailboxMessage",
                 "Credential", "Tasks", "Resource", "ResourceRef", "NotCloudResolvable"):
        assert getattr(mobilerun_functions, name) is getattr(domains, name), name
    assert mobilerun_functions.AsyncDevice is mobilerun_core.AsyncDevice
    assert mobilerun_functions.ExecutionResult is domains.TaskResult
    for name in ("FakeDevice", "FakeDevices", "FakeMailbox", "FakeMailboxes"):
        assert getattr(mobilerun_functions.testing, name) is getattr(core_testing, name), name
    assert issubclass(mobilerun_functions.testing.FakeTasks, core_testing.FakeTasks)


def test_functions_keeps_its_own_credential_collection_and_fake_credentials():
    import mobilerun_core.domains as domains
    import mobilerun_core.testing as core_testing

    assert mobilerun_functions.Credentials is not domains.Credentials
    assert mobilerun_functions.CredentialInfo is not domains.CredentialInfo
    assert issubclass(mobilerun_functions.testing.FakeCredential, core_testing.FakeCredential)
    assert mobilerun_functions.testing.FakeCredentials is not core_testing.FakeCredentials
