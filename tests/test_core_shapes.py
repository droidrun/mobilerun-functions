"""Functions on real mobilerun-core: native observations, protected credential typing.

The device is the real `Device` core returns; only the platform's HTTP exchange is faked
(`native_core.CloudPhone`). Core's own conversion and focus checks decide what the credential
binding sees; no case here recomputes them.
"""

from __future__ import annotations

import asyncio
import json
import traceback
import warnings
from typing import Any
from unittest.mock import AsyncMock, call

import pytest
from mobilerun_core import Credentials, Device, Secret
from mobilerun_core.compat.warning import MobilerunCoreDeprecationWarning
from mobilerun_core.domains import Credential
from native_core import (
    CREDENTIAL_ID,
    DEVICE_ID,
    FOCUSED_FIELD,
    PACKAGE,
    PNG,
    credential,
    local_payload,
    phone_state,
    real_observation,
    ui_payload,
)
from test_bindings import source

from mobilerun_functions import NotAvailableError, type_credential
from mobilerun_functions._internal.bindings import bind_collection
from mobilerun_functions._internal.common import LoopOwner

NOT_FOCUSED = "no text field is focused; tap the field before typing a credential"
NOT_FOREGROUND = "the credential's package is not in the foreground; open it first"
UNKNOWN_FOREGROUND = "the foreground app is unknown; credentials are not typed"
REJECTED = "device rejected credential input"
PASSWORD = "file-secret-value"
CLI = ["--device-id", DEVICE_ID]
NO_FOCUS_TREE = {**FOCUSED_FIELD, "isFocused": False}


@pytest.fixture
def credentials_file(tmp_path):
    path = tmp_path / "credentials.yaml"
    path.write_text(f'com.example:\n  work:\n    password: "{PASSWORD}"\n')
    path.chmod(0o600)
    bindings = tmp_path / "bindings.json"
    bindings.write_text(json.dumps({"vault": {"file": str(path), "account": "com.example/work"}}))
    return ["--bindings-file", str(bindings)]


def type_script(body: str = 'await type_credential(ctx.device, ctx.vault, "password")') -> str:
    return source(
        'device: Device\nvault: Credential = binding(package="com.example")', body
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
        result = run_script(source("device: Device", NATIVE_BODY), extra_args=CLI)
    assert result.code == 0, result.err
    report = json.loads(result.out)
    assert report["type"] == "DriverDevice"
    assert report["package"] == PACKAGE
    assert report["geometry"] == [10, 10]
    assert report["device_id"] == DEVICE_ID
    assert report["screenshot"] == PNG.decode("latin-1")
    assert report["app"] == [PACKAGE, "Example", 7]
    assert cloud_phone.actions("POST", "/tap") == [{"x": 3, "y": 7}]
    methods = [method for method, _, _ in cloud_phone.requests]
    assert "DELETE" not in methods  # nothing is created or terminated for an existing device


def test_a_cloud_device_is_connected_without_humanization(cloud_phone, run_script):
    result = run_script(source("device: Device", "await ctx.device.tap(1, 2)"), extra_args=CLI)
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
        type_script("print(tuple(f.field_type for f in ctx.vault.info.fields))"),
        extra_args=[*CLI, *credentials_file],
    )
    assert result.out == "('password',)\n"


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

def adapter(device: Any = None, value: str = PASSWORD) -> Any:
    from mobilerun_sdk import AsyncMobilerun
    from mobilerun_sdk.types.credential_retrieve_field_response import (
        CredentialRetrieveFieldResponse,
    )
    from mobilerun_sdk.types.credential_retrieve_response import CredentialRetrieveResponse
    from mobilerun_sdk.types.credentials.package_list_response import PackageListResponse

    sdk = AsyncMock(spec=AsyncMobilerun)
    sdk.credentials = AsyncMock()
    sdk.credentials.packages.list.return_value = PackageListResponse.construct(
        data=[credential()]
    )
    sdk.credentials.retrieve.return_value = CredentialRetrieveResponse.model_validate(
        {"data": credential()}
    )
    # with_options is synchronous and returns a separate client for field reads.
    scoped = sdk.with_options.return_value
    scoped.credentials = AsyncMock()
    scoped.credentials.retrieve_field.return_value = CredentialRetrieveFieldResponse.model_validate(
        {"data": credential(value=value)}
    )
    store = bind_collection(
        Credentials(client=sdk), Credential, LoopOwner(), package=PACKAGE,
        run_device=device,
    )
    return asyncio.run(store.get(CREDENTIAL_ID))


def mock_device(**state: Any) -> AsyncMock:
    device = AsyncMock(spec=Device)
    device.observe.return_value = real_observation(
        local_payload(phone_state(**state), FOCUSED_FIELD)
    )
    return device


def refusal(guard: Any, device: Any) -> str:
    with pytest.raises(NotAvailableError) as refused:
        asyncio.run(type_credential(device, guard, "password"))
    return str(refused.value)


def test_the_adapter_types_a_secret_through_core_and_never_raw_text():
    device = mock_device()
    asyncio.run(type_credential(device, adapter(device), "password"))
    assert device.observe.await_args_list == [call(screenshot=False)] * 2
    (secret,), kwargs = device.type_secret.await_args
    assert isinstance(secret, Secret) and secret.reveal() == PASSWORD
    assert kwargs == {"package": "com.example"}
    device.type.assert_not_awaited()
    assert PASSWORD not in repr(device.mock_calls)


def test_failed_typing_traceback_has_no_plaintext():
    device = mock_device()
    device.type_secret.side_effect = RuntimeError("typing failed")
    with pytest.raises(NotAvailableError, match=REJECTED) as refused:
        asyncio.run(type_credential(device, adapter(device), "password"))
    device.type_secret.assert_awaited_once()
    frame = refused.value.__traceback__
    while frame is not None:
        assert PASSWORD not in repr(frame.tb_frame.f_locals)
        frame = frame.tb_next
    assert PASSWORD not in "".join(traceback.format_exception(refused.value))


def test_the_adapter_refuses_another_device_even_with_valid_focus():
    run_device, other = mock_device(), mock_device()
    assert "device is not the run's device" in refusal(adapter(run_device), other)
    other.observe.assert_not_awaited()
    other.type_secret.assert_not_awaited()
    run_device.type_secret.assert_not_awaited()


def test_the_adapter_refuses_an_observation_without_phone_state():
    device = AsyncMock(spec=Device)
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
    guard = adapter(device, "")
    assert refusal(guard, device) == "ctx.credentials credential field could not be read"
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
handler = Collect()
logging.getLogger().addHandler(handler)  # attached after the run started
try:
    await ctx.device.type("control-secret-value")
    await type_credential(ctx.device, ctx.vault, "password")
finally:
    logging.getLogger().removeHandler(handler)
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

    names = ("mobilerun_sdk", "mobilerun_core_local", "async_adbutils", "httpx", "httpcore")
    for name in names:
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    device = mock_device()

    async def chatty(secret: Secret, **kwargs: Any) -> None:
        for name in names:
            logging.getLogger(name).debug("request body %s", secret.reveal())

    device.type_secret.side_effect = chatty
    asyncio.run(type_credential(device, adapter(device), "password"))
    assert PASSWORD not in caplog.text
    assert [logging.getLogger(name).level for name in names] == [logging.DEBUG] * len(names)


def test_the_slot_gate_reads_the_first_screen_under_quiet_logs(monkeypatch, caplog):
    import logging

    logger = logging.getLogger("mobilerun_sdk.ui")
    monkeypatch.setattr(logger, "level", logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    reads = []

    def chatty(package: str) -> AsyncMock:
        device = mock_device(package=package)
        screen = device.observe.return_value

        async def observe(**kwargs: Any) -> Any:
            reads.append(kwargs)
            logger.debug("ui tree read %s: screen-text-marker", len(reads))
            return screen

        device.observe.side_effect = observe
        return device

    device = chatty("com.example")
    asyncio.run(type_credential(device, adapter(device), "password"))
    assert len(reads) == 2
    other = chatty("com.other")
    assert NOT_FOREGROUND in refusal(adapter(other), other)
    assert "screen-text-marker" not in caplog.text
    logger.debug("after-marker")
    assert "after-marker" in caplog.text
    assert logger.level == logging.DEBUG


# Core's approval gate: the factory Functions builds approves `tap_element` and nothing else

TAP_ELEMENT_BODY = """
observation = await ctx.device.observe(screenshot=False)
(field,) = observation.find_nodes(class_name="android.widget.EditText")
print(await ctx.device.tap_element(field))
""".strip().replace("\n", "\n    ")

GATED_BODY = """
from mobilerun_core import HitlDenied
try:
    await ctx.device.delete_file("/sdcard/a.txt")
except HitlDenied as denied:
    print(denied.action)
    print(denied.reason)
""".strip().replace("\n", "\n    ")


def test_tap_element_is_approved_through_the_functions_built_factory(cloud_phone, run_script):
    result = run_script(source("device: Device", TAP_ELEMENT_BODY), extra_args=CLI)
    assert result.code == 0, result.err
    assert result.out == "(5, 5)\n"
    assert cloud_phone.actions("POST", "/tap") == [{"x": 5, "y": 5}]


def test_a_gated_core_action_is_denied_without_any_device_request(cloud_phone, run_script):
    result = run_script(source("device: Device", GATED_BODY), extra_args=CLI)
    assert result.code == 0, result.err
    assert result.out == (
        "device.delete_file\n"
        "not allowed in Functions runs; only tap_element and "
        "installs by app identifier (AppIdentity) without reinstall from the device owner's "
        "app library or the Mobilerun store are approved\n"
    )
    # Eager inventory, capabilities and state; no write.
    assert [method for method, _, _ in cloud_phone.requests] == ["GET"] * 3


# B1: a real core handle whose backend has no protected input

class RawDriver:
    """A caller-supplied driver: it reads a valid focused tree but declares no protected read."""

    platform = "Android"
    supported = {"get_ui_tree", "input_text", "tap", "screenshot"}

    def __init__(self) -> None:
        self.writes: list[str] = []

    async def connect(self) -> None:
        return None

    async def get_ui_tree(self, **kwargs: Any) -> dict[str, Any]:
        return local_payload(phone_state(), FOCUSED_FIELD)

    async def input_text(self, text: str, clear: bool = False) -> bool:
        self.writes.append(text)
        return True


def test_a_backend_without_protected_input_is_refused_with_zero_raw_writes():
    driver = RawDriver()
    device = __import__("mobilerun_core").DriverDevice.from_driver(driver, platform_hint="android")
    guard = adapter(device)

    async def attempt() -> None:
        observation = await device.observe(screenshot=False)  # package and focus are valid
        assert observation.phone_state.package_name == PACKAGE
        await type_credential(device, guard, "password")

    with pytest.raises(NotAvailableError) as refused:
        asyncio.run(attempt())
    assert str(refused.value).endswith(REJECTED)
    assert driver.writes == []


# B2: Core's public action hooks see masked arguments; a failing hook leaks nothing

HOOK_BODY = """
from mobilerun_functions import NotAvailableError, type_credential, ref, wait_or_stop
seen = []

async def before(device, call):
    seen.append(dict(call.action.arguments))
    if HOSTILE:
        raise ValueError("hook saw file-secret-value " + str(call.action.arguments))

async def after(device, event):
    seen.append(dict(event.action.arguments))
    seen.append(repr(event.exception))

async with ctx.device.use_action_hooks(before=before, after=after):
    try:
        await type_credential(ctx.device, ctx.vault, "password")
    except NotAvailableError as exc:
        print("refused", exc, exc.__cause__, exc.__context__)
print(seen)
""".strip().replace("\n", "\n    ")


@pytest.mark.parametrize("hostile,rejected", [
    (False, False), (True, False), (False, True),
], ids=["hooks-observe", "before-hook-fails", "write-fails"])
def test_action_hooks_see_a_masked_secret_and_failures_stay_safe(
    cloud_phone, run_script, credentials_file, monkeypatch, hostile, rejected
):
    import logging

    names = ("mobilerun_sdk", "mobilerun_core_local", "async_adbutils", "httpx", "httpcore")
    for name in names:
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)
    cloud_phone.keyboard_status = 400 if rejected else 200
    body = HOOK_BODY.replace("HOSTILE", str(hostile))
    result = run_script(type_script(body), extra_args=[*CLI, *credentials_file])
    assert result.code == 0, result.err
    assert PASSWORD not in result.out + result.err + json.dumps(result.envelope)
    assert "'secret': '***'" in result.out  # the hooks saw the masked argument
    if hostile or rejected:
        assert f"refused ctx.credentials {REJECTED} None None\n" in result.out
    if rejected:
        assert "SecretInputRejected('Protected action failed')" in result.out  # detached by core
    assert [logging.getLogger(name).level for name in names] == [logging.DEBUG] * len(names)


def test_overlapping_field_reads_keep_sdk_debug_logs_quiet_and_levels_untouched(monkeypatch):
    import logging

    logger = logging.getLogger("mobilerun_sdk")
    monkeypatch.setattr(logger, "level", logging.DEBUG)
    seen = []

    class Collect(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    handler = Collect(logging.DEBUG)
    logger.addHandler(handler)
    device = mock_device()
    login = adapter(device)

    async def exercise():
        both_typing = asyncio.Event()
        first_done = asyncio.Event()

        async def type_secret(secret, **kwargs):
            logger.debug("body %s", secret.reveal())
            if device.type_secret.await_count == 1:
                await both_typing.wait()
                return
            both_typing.set()
            await first_done.wait()
            logger.debug("second body %s", secret.reveal())

        device.type_secret.side_effect = type_secret
        first = asyncio.create_task(type_credential(device, login, "password"))
        second = asyncio.create_task(type_credential(device, login, "password"))
        await first
        first_done.set()
        await second

    try:
        asyncio.run(exercise())
    finally:
        logger.removeHandler(handler)
    assert seen == []
    assert logger.level == logging.DEBUG
