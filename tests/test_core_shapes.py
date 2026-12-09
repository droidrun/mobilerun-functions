"""Functions on real mobilerun-core 2: native observations, protected credential typing.

The device is the real `AsyncDevice` core returns; only the platform's HTTP exchange is faked
(`native_core.CloudPhone`). Core's own conversion and focus checks decide what the credential
binding sees; no case here recomputes them.
"""

from __future__ import annotations

import asyncio
import json
import warnings
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mobilerun_core import AsyncDevice, Secret
from mobilerun_core.compat.warning import MobilerunCoreDeprecationWarning
from native_core import (
    DEVICE_ID,
    FOCUSED_FIELD,
    PACKAGE,
    PNG,
    local_payload,
    phone_state,
    real_observation,
    ui_payload,
)
from test_bindings import source

from mobilerun_functions import NotAvailableError
from mobilerun_functions._adapters.credentials import Credential, CredentialsAdapter

NOT_FOCUSED = "no text field is focused; tap the field before typing a credential"
NOT_FOREGROUND = "the bound package is not in the foreground; open it first"
UNKNOWN_FOREGROUND = "the foreground app is unknown; credentials are not typed"
REJECTED = "device rejected credential input"
PASSWORD = "file-secret-value"
CLI = ["--device-id", DEVICE_ID]
NO_FOCUS_TREE = {**FOCUSED_FIELD, "isFocused": False}


@pytest.fixture
def credentials_file(tmp_path):
    path = tmp_path / "credentials.yaml"
    path.write_text(f'work: "{PASSWORD}"\n')
    path.chmod(0o600)
    return ["--credentials-file", str(path)]


def type_script(body: str = 'await ctx.vault.type_field(ctx.device, "password")') -> str:
    return source(
        'device: AsyncDevice\nvault: Credentials = binding(package="com.example")', body
    )


# H1: the original native handle, typed outputs, no projection

NATIVE_BODY = """
import json
device = ctx.device
await device.tap(3, 7)
observation = await device.observe(screenshot=False)
apps = await device.list_apps()
print(json.dumps({
    "type": type(device).__mro__[1].__name__,
    "package": observation.phone_state.package_name,
    "geometry": list(observation.geometry.input_size),
    "device_id": device.device_id,
    "screenshot": (await device.screenshot_bytes()).decode("latin-1"),
    "app": [apps[0].identity.app_id, apps[0].name, apps[0].identity.version_code],
}))
""".strip().replace("\n", "\n    ")


def test_the_script_gets_the_native_async_device_and_typed_values(cloud_phone, run_script):
    with warnings.catch_warnings():
        warnings.simplefilter("error", MobilerunCoreDeprecationWarning)
        result = run_script(source("device: AsyncDevice", NATIVE_BODY), extra_args=CLI)
    assert result.code == 0, result.err
    report = json.loads(result.out)
    assert report["type"] == "AsyncDevice"
    assert report["package"] == PACKAGE
    assert report["geometry"] == [10, 10]
    assert report["device_id"] == DEVICE_ID
    assert report["screenshot"] == PNG.decode("latin-1")
    assert report["app"] == [PACKAGE, "Example", 7]
    assert cloud_phone.actions("POST", "/tap") == [{"x": 3, "y": 7}]
    methods = [method for method, _, _ in cloud_phone.requests]
    assert "DELETE" not in methods  # nothing is created or terminated for an existing device


def test_a_cloud_device_is_connected_without_humanization(cloud_phone, run_script):
    result = run_script(source("device: AsyncDevice", "await ctx.device.tap(1, 2)"), extra_args=CLI)
    assert result.code == 0, result.err
    assert cloud_phone.actions("POST", "/tap") == [{"x": 1, "y": 2}]  # no `humanize` in the body


# H4: protected typing through core

def test_a_matching_app_and_a_focused_editable_field_dispatch_one_protected_input(
    cloud_phone, run_script, credentials_file
):
    result = run_script(type_script(), extra_args=[*CLI, *credentials_file])
    assert result.code == 0, result.err
    assert cloud_phone.typed() == [PASSWORD]
    # core reads a fresh unfiltered tree before the protected write: `type` never does
    paths = [path for _, path, _ in cloud_phone.requests]
    keyboard = max(i for i, path in enumerate(paths) if path.endswith("/keyboard"))
    assert paths[keyboard - 1].endswith("/ui-state?filter=false")
    assert PASSWORD not in result.out + result.err + json.dumps(result.envelope)


def test_a_credential_list_has_field_names_only(cloud_phone, run_script, credentials_file):
    result = run_script(
        type_script("print(await ctx.vault.list())"), extra_args=[*CLI, *credentials_file]
    )
    assert result.out == "[{'package': 'com.example', 'name': 'work', 'fields': ['password']}]\n"


# E2-focus: core's tree evidence decides, whatever the phone state claims

@pytest.mark.parametrize("payload", [
    ui_payload(phone_state(), NO_FOCUS_TREE),
    ui_payload(phone_state(focused=False, editable=True), NO_FOCUS_TREE),
    ui_payload(phone_state(focused=True, editable=None), NO_FOCUS_TREE),
    {**ui_payload(phone_state(), FOCUSED_FIELD), "degraded": True},
], ids=["tree-says-no-focus", "no-focused-element", "editable-absent", "degraded-tree"])
def test_a_field_that_core_cannot_confirm_as_focused_is_refused(
    cloud_phone, run_script, credentials_file, payload
):
    cloud_phone.payload = payload
    result = run_script(type_script(), extra_args=[*CLI, *credentials_file])
    assert result.code == 1
    message = result.envelope["error"]["message"]
    assert message == f"NotAvailableError: ctx.credentials {NOT_FOCUSED}"
    assert cloud_phone.typed() == []
    assert PASSWORD not in result.err + json.dumps(result.envelope)


def test_a_rejected_write_is_a_fixed_error_that_never_echoes_the_value(
    cloud_phone, run_script, credentials_file
):
    cloud_phone.keyboard_status = 400  # the platform's error body repeats the typed text
    result = run_script(type_script(), extra_args=[*CLI, *credentials_file])
    assert result.code == 1
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.credentials {REJECTED}"
    assert PASSWORD not in result.out + result.err + json.dumps(result.envelope)


# E2-package / E6: the package check reads only core's typed `phone_state.package_name`

@pytest.mark.parametrize("state,message", [
    (phone_state(package="com.other"), NOT_FOREGROUND),
    (phone_state(package="com.android.systemui", activityName="com.example/.MainActivity"),
     NOT_FOREGROUND),
    (phone_state(package=None), UNKNOWN_FOREGROUND),
    (phone_state(package=None, currentApp=PACKAGE), UNKNOWN_FOREGROUND),
    (phone_state(package=None, currentApp=PACKAGE, activityName="com.example/.Main"),
     UNKNOWN_FOREGROUND),
], ids=[
    "other-app", "systemui-with-bound-activity", "unknown-app", "label-equal-to-package",
    "label-and-activity-of-package",
])
def test_a_foreground_that_is_not_the_bound_package_is_refused_with_valid_focus(
    cloud_phone, run_script, credentials_file, state, message
):
    cloud_phone.payload = ui_payload(state, FOCUSED_FIELD)
    result = run_script(type_script(), extra_args=[*CLI, *credentials_file])
    assert result.code == 1
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.credentials {message}"
    assert cloud_phone.typed() == []


def test_the_local_portal_payload_reads_the_same_native_facts():
    observation = real_observation(local_payload(phone_state(), FOCUSED_FIELD))
    assert observation.phone_state.package_name == PACKAGE
    assert observation.focus_evidence.value == "focused"


# The adapter alone, against a spec'd mock: only the named guard can fail in each row

def adapter(device: Any = None) -> CredentialsAdapter:
    guard = CredentialsAdapter([Credential(PACKAGE, "work", {"password": PASSWORD})], PACKAGE)
    guard.run_device = device
    return guard


def mock_device(**state: Any) -> AsyncMock:
    device = AsyncMock(spec=AsyncDevice)
    device.observe.return_value = real_observation(
        local_payload(phone_state(**state), FOCUSED_FIELD)
    )
    return device


def refusal(guard: CredentialsAdapter, device: Any) -> str:
    with pytest.raises(NotAvailableError) as refused:
        asyncio.run(guard.type_field(device, "password"))
    return str(refused.value)


def test_the_adapter_types_a_secret_through_core_and_never_raw_text():
    device = mock_device()
    asyncio.run(adapter(device).type_field(device, "password"))
    device.observe.assert_awaited_once_with(screenshot=False)
    (secret,), kwargs = device.type_secret.await_args
    assert isinstance(secret, Secret) and secret.reveal() == PASSWORD and kwargs == {}
    device.type.assert_not_awaited()
    assert PASSWORD not in repr(device.mock_calls)


@pytest.mark.parametrize("state,message", [
    ({"package": "com.other"}, NOT_FOREGROUND),
    ({"package": None}, UNKNOWN_FOREGROUND),
], ids=["different-app", "unknown-app"])
def test_the_adapter_refuses_another_or_unknown_app_without_dispatch(state, message):
    device = mock_device(**state)
    assert message in refusal(adapter(device), device)
    device.type_secret.assert_not_awaited()
    device.type.assert_not_awaited()


def test_the_adapter_refuses_another_device_even_with_valid_focus():
    run_device, other = mock_device(), mock_device()
    assert "device is not the run's device" in refusal(adapter(run_device), other)
    other.observe.assert_not_awaited()
    other.type_secret.assert_not_awaited()
    run_device.type_secret.assert_not_awaited()


def test_the_adapter_refuses_an_observation_without_phone_state():
    device = AsyncMock(spec=AsyncDevice)
    device.observe.return_value = real_observation({"a11y_tree": FOCUSED_FIELD})
    assert UNKNOWN_FOREGROUND in refusal(adapter(device), device)
    device.type_secret.assert_not_awaited()


@pytest.mark.parametrize("device", [None, "other"])
def test_credentials_without_a_run_device_refuse(device):
    other = mock_device() if device else None
    assert "device is not the run's device" in refusal(adapter(None), other)
    if other is not None:
        other.type_secret.assert_not_awaited()


def test_an_empty_stored_field_is_refused_by_core_before_any_dispatch():
    device = mock_device()
    guard = CredentialsAdapter([Credential(PACKAGE, "work", {"password": ""})], PACKAGE)
    guard.run_device = device
    assert REJECTED in refusal(guard, device)
    device.type_secret.assert_not_awaited()
    device.type.assert_not_awaited()


@pytest.mark.parametrize("failing", ["observe", "type_secret"])
def test_a_hostile_driver_exception_never_reaches_the_caller(failing):
    device = mock_device()
    getattr(device, failing).side_effect = ValueError(f"driver says {PASSWORD}")
    message = refusal(adapter(device), device)
    assert message.endswith(REJECTED)
    assert PASSWORD not in message


# E2-secret: nothing the typing path logs, even at DEBUG and with a handler added mid-run

LOG_BODY = """
import logging
records = []
class Collect(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())
logging.getLogger().addHandler(Collect())  # attached after the run started
await ctx.device.type("control-secret-value")
await ctx.vault.type_field(ctx.device, "password")
print(any("control-secret-value" in line for line in records))
print(any("file-secret-value" in line for line in records))
""".strip().replace("\n", "\n    ")


def test_credential_typing_stays_out_of_debug_logs(
    cloud_phone, run_script, credentials_file, monkeypatch, caplog
):
    import logging

    names = ("mobilerun_sdk", "httpx", "httpcore")
    for name in names:
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)  # MOBILERUN_LOG=debug
    monkeypatch.setattr(logging.getLogger(), "level", logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    result = run_script(type_script(LOG_BODY), extra_args=[*CLI, *credentials_file])
    assert result.code == 0, result.err
    # control: an ordinary `type` is visible to the same handler, so the capture can see values
    assert result.out == "True\nFalse\n"
    assert PASSWORD not in caplog.text + result.err
    assert cloud_phone.typed() == ["control-secret-value", PASSWORD]
    assert [logging.getLogger(name).level for name in names] == [logging.DEBUG] * 3


def test_the_adapter_keeps_a_chatty_driver_from_logging_the_value(monkeypatch, caplog):
    import logging

    names = ("mobilerun_sdk", "httpx", "httpcore")
    for name in names:
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    device = mock_device()

    async def chatty(secret: Secret) -> None:
        for name in names:
            logging.getLogger(name).debug("request body %s", secret.reveal())

    device.type_secret.side_effect = chatty
    asyncio.run(adapter(device).type_field(device, "password"))
    assert PASSWORD not in caplog.text
    assert [logging.getLogger(name).level for name in names] == [logging.DEBUG] * 3
