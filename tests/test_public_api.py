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
    "CloudLifecycleError",
    "Device",
    "Context",
    "Credential",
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
    "Mailboxes",
    "NotAvailableError",
    "NotCloudResolvable",
    "ObjectReadyError",
    "PendingUploadsLimitError",
    "PhoneNumber",
    "PhoneNumbers",
    "Proxies",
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
    "ref",
    "interface_of",
    "type_credential",
    "wait_or_stop",
]

TESTING_EXPORTS = [
    "FakeAI",
    "FakeCredential",
    "FakeCredentials",
    "FakeDevice",
    "FakeDevices",
    "FakeMailbox",
    "FakeMailboxes",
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


def test_internal_holds_only_the_runtime():
    internal = Path(mobilerun_functions.__file__).parent / "_internal"
    assert {item.name for item in internal.iterdir() if item.name != "__pycache__"} == {
        "__init__.py", "ai.py", "api", "bindings.py", "cli.py", "common.py", "connection.py",
        "constants.py", "device.py", "devices.py", "files", "io.py", "run", "script", "tasks.py",
    }


def test_functions_reexports_the_core_domains_as_the_same_objects():
    import mobilerun_core
    import mobilerun_core.domains as domains
    import mobilerun_core.testing as core_testing
    from mobilerun_core.domains import cloud

    assert mobilerun_functions.Proxy is domains.Proxy
    for name in ("PhoneNumber", "PhoneNumbers", "Proxies",
                 "Device", "Mailbox", "Mailboxes",
                 "Credential", "Tasks", "Resource", "ResourceRef", "NotCloudResolvable",
                 "ref", "interface_of"):
        assert getattr(mobilerun_functions, name) is getattr(domains, name), name
    assert mobilerun_functions.Device is mobilerun_core.Device
    assert mobilerun_functions.CloudLifecycleError is mobilerun_core.CloudLifecycleError
    assert mobilerun_functions.ObjectReadyError is cloud.ObjectReadyError
    assert mobilerun_functions.Devices is not domains.Devices
    for name in ("FakeDevice", "FakeDevices", "FakeMailbox", "FakeMailboxes"):
        assert getattr(mobilerun_functions.testing, name) is getattr(core_testing, name), name
    for name in ("FakeCredential", "FakeCredentials", "FakeTasks"):
        assert getattr(mobilerun_functions.testing, name) is getattr(core_testing, name), name
    for name in ("Credentials",):
        assert getattr(mobilerun_functions, name) is getattr(domains, name), name
