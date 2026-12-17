"""The device binding is Core's own `Device`, connected and closed on the runner loop."""

from __future__ import annotations

import asyncio
import json
import sys
import types
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from mobilerun_core import AppIdentity, Device, HitlDenied
from mobilerun_core.domains import Credential
from mobilerun_sdk.types.devices.app_list_installs_response import AppListInstallsResponse
from mobilerun_sdk.types.devices.app_list_response import AppListResponseItem
from test_bindings import source

from mobilerun_functions import Context, EntryPointError, NotAvailableError, RunInfo
from mobilerun_functions._internal.runtime.device import (
    connect_device,
    device_gate,
)
from mobilerun_functions._internal.runtime.run.connection import (
    API_BASE_URL_ENV,
    API_KEY_ENV,
    Connection,
)
from mobilerun_functions.testing import run_script as run_with_ports

SECRET = "sk-placeholder-secret-value"
BASE_URL = "https://api.example.test"
LOCAL_GESTURES = {"humanize": False}
CLOUD_UUID = "11111111-2222-3333-4444-555555555555"
DEVICE_SCRIPT = source("device: Device", "await ctx.device.tap(3, 7)")


def test_gate_approves_tap_element() -> None:
    assert device_gate("device.tap_element", {}) is None


def test_gate_approves_store_install() -> None:
    assert device_gate("device.install_app", {
        "device_id": "dev-1", "source": AppIdentity("com.example.app"),
        "reinstall": False, "grant_permissions": True,
    }) is None


@pytest.mark.parametrize("reinstall", [True, 0, 1, None, "false"])
def test_gate_denies_store_install_unless_reinstall_is_false(reinstall: Any) -> None:
    with pytest.raises(HitlDenied):
        device_gate("device.install_app", {
            "source": AppIdentity("com.example.app"), "reinstall": reinstall,
        })


@pytest.mark.parametrize("args", [
    {"source": "/tmp/app.apk", "reinstall": False},
    {"source": Path("/tmp/app.apk"), "reinstall": False},
    {"source": types.SimpleNamespace(
        app_id="com.example.app", version_code=None, version_name=None,
    ), "reinstall": False},
    {"reinstall": False},
    {"source": AppIdentity("com.example.app")},
])
def test_gate_denies_local_or_incomplete_install(args: dict[str, Any]) -> None:
    with pytest.raises(HitlDenied):
        device_gate("device.install_app", args)


@pytest.mark.parametrize("action", [
    "device.uninstall_app", "device.set_proxy", "device.delete_file",
])
def test_gate_denies_other_actions(action: str) -> None:
    with pytest.raises(HitlDenied):
        device_gate(action, {"source": AppIdentity("com.example.app"), "reinstall": False})


def test_identifier_install_sends_package_name_without_apk_url(
    cloud_phone, run_script, monkeypatch
):
    installed = AppListResponseItem.model_validate({
        "packageName": "com.example.app", "label": "Example", "isSystemApp": False,
        "versionCode": 7, "versionName": "1.2",
    })
    installs = iter([
        AppListInstallsResponse.model_validate({"installs": []}),
        AppListInstallsResponse.model_validate({"installs": [{
            "appId": "com.example.app", "platform": "android", "status": "succeeded",
            "startedAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:01Z",
        }]}),
    ])
    original_handle = cloud_phone.handle

    def handle(request: httpx.Request) -> httpx.Response:
        response = original_handle(request)
        if request.url.path.endswith("/apps/installs"):
            return httpx.Response(200, json=next(installs).model_dump(mode="json", by_alias=True))
        if request.method == "GET" and request.url.path.endswith("/apps"):
            return httpx.Response(200, json=[installed.model_dump(mode="json", by_alias=True)])
        return response

    monkeypatch.setattr(cloud_phone, "handle", handle)
    result = run_script(source("device: Device", '''
from mobilerun_core import AppIdentity
app = await ctx.device.install_app(AppIdentity("com.example.app"))
print(app.identity.app_id)
'''.strip().replace("\n", "\n    ")), extra_args=["--device-id", "dev-1"])
    assert result.code == 0, result.err
    assert result.out == "com.example.app\n"
    assert cloud_phone.actions("POST", "/apps") == [{
        "background": True, "packageName": "com.example.app",
    }]


class FakeCore:
    """Record collection selection and explicit SDK/device cleanup on the runner loop."""

    def __init__(self) -> None:
        self.clients = []
        self.gates = []
        self.connects = []
        self.events = []
        self.device = AsyncMock(spec=Device)
        self.device.id = "dev-1"
        core = self

        async def close(*args):
            core.events.append(("device-exit", asyncio.get_running_loop()))
        self.device.aclose.side_effect = close

        class Client:
            def __init__(self, *, api_key=None, base_url=None):
                core.clients.append({"api_key": api_key, "base_url": base_url})

            async def __aenter__(self):
                core.events.append(("enter", asyncio.get_running_loop()))
                return self

            async def __aexit__(self, *exc):
                core.events.append(("exit", asyncio.get_running_loop()))

        class Devices:
            def __init__(self, *, client=None, hitl_gate=None):
                core.gates.append(hitl_gate)

            async def get(self, device_id=None, **kwargs):
                core.events.append(("connect", asyncio.get_running_loop()))
                core.connects.append((device_id, kwargs))
                return core.device

        self.client = Client
        self.factory = Devices

    def install(self, monkeypatch, *, client=True):
        from mobilerun_core.local import devices
        monkeypatch.setattr("mobilerun_core.domains.CloudDevices", self.factory)
        monkeypatch.setattr(devices, "LocalDevices", self.factory)
        if client:
            monkeypatch.setattr("mobilerun_sdk.AsyncMobilerun", self.client)


@pytest.fixture
def fake_core(monkeypatch: pytest.MonkeyPatch) -> FakeCore:
    core = FakeCore()
    core.install(monkeypatch)
    monkeypatch.setenv(API_BASE_URL_ENV, BASE_URL)
    monkeypatch.setenv(API_KEY_ENV, SECRET)
    return core


@pytest.fixture
def fake_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "mobilerun_core_local", types.ModuleType("x"))


def connect(
    device_id: str | None = "dev-1",
    *,
    target: str = "cloud",
    platform: str | None = None,
    url: str | None = None,
) -> Device:
    connection = Connection.capture(False)

    async def go() -> Device:
        async with AsyncExitStack() as stack:
            return await connect_device(
                stack, device_id, target=target, platform=platform, url=url,  # type: ignore[arg-type]
                connection=connection,
            )

    return asyncio.run(go())


def test_no_device_id_raises(fake_core: FakeCore) -> None:
    with pytest.raises(NotAvailableError, match="no device"):
        connect(None)
    assert fake_core.connects == []


@pytest.mark.parametrize("missing", [API_BASE_URL_ENV, API_KEY_ENV])
@pytest.mark.parametrize("empty", [False, True])
def test_missing_env_names_the_variable(
    fake_core: FakeCore, monkeypatch: pytest.MonkeyPatch, missing: str, empty: bool
) -> None:
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    if empty:
        monkeypatch.setenv(missing, "")
    else:
        monkeypatch.delenv(missing)
    with pytest.raises(NotAvailableError) as info:
        connect()
    assert missing in str(info.value)
    assert SECRET not in str(info.value)
    assert fake_core.connects == []


def test_missing_library(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "mobilerun_core", None)  # makes the import fail
    monkeypatch.setenv(API_BASE_URL_ENV, BASE_URL)
    monkeypatch.setenv(API_KEY_ENV, SECRET)
    with pytest.raises(NotAvailableError, match="mobilerun-core is not installed") as info:
        connect()
    assert SECRET not in str(info.value)


def test_cloud_connects_the_cloud_backend_without_humanizing(fake_core: FakeCore) -> None:
    assert connect("dev-42") is fake_core.device
    assert fake_core.clients == [{"api_key": SECRET, "base_url": BASE_URL}]
    assert fake_core.connects == [("dev-42", {})]


def local_connect(device_id: str | None = None, **kwargs: Any) -> Device:
    return connect(device_id, target="local", **kwargs)


@pytest.mark.parametrize("target", ["cloud", "local"])
def test_every_factory_is_built_with_the_functions_gate(
    fake_core: FakeCore, fake_local: None, target: str
) -> None:
    connect("dev-1", target=target)
    assert fake_core.gates == [device_gate]


def test_local_adb_serial_has_no_bearer_and_needs_no_cloud_env(
    fake_core: FakeCore, fake_local: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(API_BASE_URL_ENV)
    monkeypatch.delenv(API_KEY_ENV)
    assert local_connect("emulator-5554") is fake_core.device
    assert fake_core.clients == []
    assert fake_core.connects == [
        ("emulator-5554", {"backend": "local-android-adb", "platform": None, **LOCAL_GESTURES})
    ]


def test_local_android_never_opens_a_cloud_device(fake_core: FakeCore, fake_local: None) -> None:
    local_connect("emulator-5554", platform="android")
    assert [kwargs["backend"] for _, kwargs in fake_core.connects] == ["local-android-adb"]


def test_local_android_url(fake_core: FakeCore, fake_local: None) -> None:
    local_connect(None, platform="android", url="http://10.0.0.5:8080")
    assert fake_core.connects == [
        (
            "http://10.0.0.5:8080",
            {"backend": "local-android-http", "platform": "android", **LOCAL_GESTURES},
        )
    ]


def test_local_ios_url(fake_core: FakeCore, fake_local: None) -> None:
    local_connect(None, platform="ios", url="http://10.0.0.5:6643")
    assert fake_core.connects == [
        ("http://10.0.0.5:6643", {"backend": "local-ios-http", "platform": "ios", **LOCAL_GESTURES})
    ]


def test_local_without_device_or_url_uses_core_message(
    fake_core: FakeCore, fake_local: None
) -> None:
    async def boom(self: Any, device_id: str | None, **kwargs: Any) -> object:
        raise ValueError("local-android-adb connect requires an ADB serial")

    fake_core.factory.get = boom  # type: ignore[method-assign]
    with pytest.raises(NotAvailableError, match="requires an ADB serial"):
        local_connect(None)


def test_local_core_value_error_is_one_line(fake_core: FakeCore, fake_local: None) -> None:
    async def boom(self: Any, device_id: str | None, **kwargs: Any) -> object:
        raise ValueError("local-android-http connect requires\nurl=...")

    fake_core.factory.get = boom  # type: ignore[method-assign]
    with pytest.raises(NotAvailableError) as info:
        local_connect("x")
    assert "\n" not in str(info.value)
    assert "requires url=..." in str(info.value)


@pytest.mark.parametrize("missing", ["mobilerun_core", "mobilerun_core_local"])
def test_local_backend_missing_names_extra(
    fake_core: FakeCore, fake_local: None, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setitem(sys.modules, missing, None)
    with pytest.raises(NotAvailableError, match=r"mobilerun-functions\[local\]"):
        local_connect("x")
    assert fake_core.connects == []


def test_the_factory_is_closed_when_connecting_fails(fake_core: FakeCore) -> None:
    async def boom(self: Any, device_id: str | None, **kwargs: Any) -> object:
        raise RuntimeError("down")

    fake_core.factory.get = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        connect()
    assert [name for name, _ in fake_core.events] == ["enter", "exit"]


def test_executor_argv_is_the_cloud_call(fake_core: FakeCore, run_script: Any) -> None:
    result = run_script(DEVICE_SCRIPT, extra_args=["--device-id", CLOUD_UUID])
    assert result.code == 0 and result.envelope["ok"] is True
    assert fake_core.clients == [{"api_key": SECRET, "base_url": BASE_URL}]
    assert fake_core.connects == [(CLOUD_UUID, {})]
    fake_core.device.tap.assert_awaited_once_with(3, 7)  # the very object core returned
    assert SECRET not in json.dumps(result.envelope) + result.err


def test_cli_local_flags(fake_core: FakeCore, fake_local: None, run_script: Any) -> None:
    result = run_script(
        DEVICE_SCRIPT,
        extra_args=[
            "--device-target", "local", "--device-platform", "ios", "--device-url", "http://h:1",
        ],
    )  # fmt: skip
    assert result.code == 0 and result.envelope["ok"] is True
    assert fake_core.connects == [
        ("http://h:1", {"backend": "local-ios-http", "platform": "ios", **LOCAL_GESTURES})
    ]
    assert SECRET not in json.dumps(result.envelope) + result.err


@pytest.mark.parametrize("flags", [["--device-url", "http://h:1"], ["--device-platform", "ios"]])
def test_local_only_flags_need_local_target(
    fake_core: FakeCore, run_script: Any, capsys: Any, flags: list[str]
) -> None:
    with pytest.raises(SystemExit) as info:
        run_script(DEVICE_SCRIPT, extra_args=["--device-id", CLOUD_UUID, *flags])
    assert info.value.code == 64  # the parser's usual usage-error exit
    assert "--device-target local" in capsys.readouterr().err
    assert fake_core.connects == []


@pytest.mark.parametrize("environment,cloud_flags", [("cloud", []), ("local", ["--cloud"])])
def test_binding_cloud_ignores_local_flags_and_import_environment_changes(
    fake_core, fake_local, monkeypatch, run_script, environment, cloud_flags
):
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", environment)
    flags = [
        "--device-id", "dev-1", "--device-target", "local", "--device-url", "http://local",
        *cloud_flags,
    ]
    script = source("device: Device", 'await ctx.device.tap(3, 7)', before='''
import os
os.environ["MOBILERUN_FUNCTIONS_ENV"] = "local"
os.environ["MOBILERUN_API_KEY"] = "changed-by-script"
os.environ["MOBILERUN_BASE_URL"] = "https://changed.example.test"
''')
    result = run_script(script, extra_args=flags)
    assert result.code == 0, result.err
    assert fake_core.connects == [("dev-1", {})]
    assert fake_core.clients == [{"api_key": SECRET, "base_url": BASE_URL}]
    fake_core.device.tap.assert_awaited_once_with(3, 7)
    assert SECRET not in result.err + json.dumps(result.envelope)


def file_args(path, **options):
    bindings = path.with_name("bindings.json")
    bindings.write_text(json.dumps({"vault": {"file": str(path), **options}}))
    return ["--bindings-file", str(bindings)]


def test_binding_local_flags_and_file_credentials(fake_core, fake_local, tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text('com.example:\n  work:\n    password: "file-secret-value"\n')
    path.chmod(0o600)
    script = source(
        'device: Device\nvault: Credentials = binding(package="com.example")',
        'print([item async for item in ctx.vault.list()])',
    )
    result = run_script(script, extra_args=[
        "--device-id", "emulator-5554", "--device-target", "local",
        *file_args(path),
    ])
    assert result.code == 0, result.err
    assert fake_core.connects == [
        ("emulator-5554", {"backend": "local-android-adb", "platform": None, "humanize": False})
    ]
    assert fake_core.clients == []
    assert "file-secret-value" not in result.out + result.err + json.dumps(result.envelope)


LOOP_PROBE = "import asyncio, os, signal"


@pytest.mark.parametrize("outcome", ["result", "script-error", "late-binding-failure", "cancelled"])
def test_the_factory_runs_and_closes_on_the_runner_loop_on_every_exit(
    fake_core, run_script, outcome, tmp_path
):
    body = {
        "result": 'print(id(asyncio.get_running_loop())); await ctx.device.tap(1, 2)',
        "script-error": 'print(id(asyncio.get_running_loop())); raise RuntimeError("boom")',
        "late-binding-failure": 'print("MAIN")',
        "cancelled": (
            'print(id(asyncio.get_running_loop())); os.kill(os.getpid(), signal.SIGTERM); '
            'await asyncio.sleep(5)'
        ),
    }[outcome]
    args = ["--device-id", "dev-1"]
    declarations = "device: Device"
    if outcome == "late-binding-failure":
        args.extend(file_args(tmp_path / "missing.yaml", account="work"))
        declarations += '\nvault: Credential = binding(package="com.example")'
    result = run_script(
        source(declarations, body, before=f"\n{LOOP_PROBE}\n"), extra_args=args,
    )
    assert result.code == (0 if outcome == "result" else 1), result.err
    assert [name for name, _ in fake_core.events] == ["enter", "connect", "device-exit", "exit"]
    (loop,) = {id(loop) for _, loop in fake_core.events}
    if outcome != "late-binding-failure":
        assert result.out.split()[0] == str(loop)
    else:
        assert "MAIN" not in result.out
    if outcome == "cancelled":
        assert result.envelope["error"]["code"] == "cancelled"


def test_every_run_connects_a_fresh_session(fake_core, run_script):
    for _ in range(2):
        assert run_script(DEVICE_SCRIPT, extra_args=["--device-id", "dev-1"]).code == 0
    names = [name for name, _ in fake_core.events]
    assert names == ["enter", "connect", "device-exit", "exit"] * 2
    loops = [id(loop) for _, loop in fake_core.events]
    assert len(set(loops[:4])) == 1 and len(set(loops[4:])) == 1


def test_an_injected_device_is_borrowed_and_nothing_is_connected(fake_core, write_script):
    device = AsyncMock(spec=Device)
    envelope = run_with_ports(write_script(DEVICE_SCRIPT), {}, device=device)
    assert envelope["ok"] is True, envelope
    device.tap.assert_awaited_once_with(3, 7)
    device.aclose.assert_not_awaited()
    assert fake_core.events == [] and fake_core.clients == []


def test_a_sync_entry_point_with_a_supplied_mock_device_fails_early(write_script):
    script = write_script(source("device: Device").replace("async def main", "def main"))
    with pytest.raises(EntryPointError, match="needs an async entry point"):
        run_with_ports(script, {}, device=AsyncMock(spec=Device))


def test_undeclared_bindings_are_plain_missing_attributes() -> None:
    ctx = Context(RunInfo(run_id="r"))
    for name in ("credentials", "ai", "device"):
        assert not hasattr(ctx, name)


def test_flat_credentials_require_nested_form_without_echoing_values(tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text('work: "file-secret-value"\n')
    path.chmod(0o600)
    result = run_script(source(
        'vault: Credential = binding(package="com.example")', 'print("MAIN")',
    ), extra_args=file_args(path, account="work"))
    assert result.code == 1
    assert result.out == ""
    message = result.envelope["error"]["message"]
    assert "NotAvailableError: ctx.vault" in message
    assert "package: {credential_name: {field: value}}" in message
    assert "file-secret-value" not in result.err + json.dumps(result.envelope)


def test_file_credentials_metadata_never_returns_values(tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text('com.example:\n  work:\n    password: "file-secret-value"\n')
    path.chmod(0o600)
    script = source(
        'vault: Credentials = binding(package="com.example")',
        'from mobilerun_sdk.types.credentials.package_list_response import Data\n'
        '    info, = [item async for item in ctx.vault.list()]\n'
        '    assert isinstance(info.info, Data) and not hasattr(info, "value")\n'
        '    print(info.info.credential_name, tuple(f.field_type for f in '
        'info.info.fields), repr(info))',
    )
    result = run_script(script, extra_args=file_args(path))
    assert result.code == 0, result.err
    assert "work" in result.out and "password" in result.out
    assert "file-secret-value" not in result.out + result.err + json.dumps(result.envelope)


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604])
def test_shared_credentials_file_fails_before_main(tmp_path, run_script, mode):
    path = tmp_path / "credentials.yaml"
    path.write_text('com.example:\n  work:\n    password: "file-secret-value"\n')
    path.chmod(mode)
    result = run_script(source(
        'vault: Credential = binding(package="com.example")', 'print("MAIN")',
    ), extra_args=file_args(path, account="work"))
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.vault credentials file must have mode 600"
    )
    assert result.out == ""
    assert "file-secret-value" not in result.err + json.dumps(result.envelope)


def test_sync_bound_context_can_run_its_own_event_loop(tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text('com.example:\n  work:\n    password: "file-secret-value"\n')
    path.chmod(0o600)
    script = source(
        'vault: Credentials = binding(package="com.example")',
        'print(asyncio.run(names(ctx))[0])',
        before="\nimport asyncio\nasync def names(ctx):\n    return "
               "[c.info.credential_name async for c in ctx.vault.list()]\n",
    ).replace("async def main", "def main")
    result = run_script(script, extra_args=file_args(path))
    assert result.code == 0, result.err
    assert result.out == "work\n"


def test_missing_yaml_reports_install_extra(tmp_path, monkeypatch, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text('com.example:\n  work:\n    password: "file-secret-value"\n')
    path.chmod(0o600)
    monkeypatch.setitem(sys.modules, "yaml", None)
    result = run_script(source('vault: Credential = binding(package="com.example")'),
                        extra_args=file_args(path, account="work"))
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.vault reading a credentials file needs PyYAML; "
        "install it with `pip install pyyaml`"
    )


def test_file_credentials_bind_to_the_declared_package_only(tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text(
        "com.example:\n  work:\n    password: file-secret-value\n"
        "com.other:\n  leak:\n    password: other-secret-value\n"
    )
    path.chmod(0o600)
    result = run_script(source(
        'vault: Credentials = binding(package="com.example")',
        'print([(info.info.credential_name, tuple(f.field_type for f in '
        'info.info.fields)) for info in [item async for item in ctx.vault.list()]])',
    ), extra_args=file_args(path))
    assert result.code == 0, result.err
    assert result.out == "[('work', ('password',))]\n"
    assert "other-secret-value" not in result.out + result.err + json.dumps(result.envelope)


def test_local_account_list_rejects_another_packages_entry(tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text("com.example: {work: {user: a}}\ncom.other: {shop: {user: b}}\n")
    path.chmod(0o600)
    result = run_script(source(
        'vault: list[Credential] = binding(package="com.example")', 'print("MAIN")',
    ), extra_args=file_args(path, accounts=["work", "shop"]))
    assert result.code == 1
    assert "ctx.vault credential not found for the declared package" in result.err
    assert result.out == ""


def test_file_credentials_never_type_another_packages_entry(
    fake_core, fake_local, tmp_path, run_script
):
    path = tmp_path / "credentials.yaml"
    path.write_text("com.other:\n  leak:\n    password: other-secret-value\n")
    path.chmod(0o600)
    result = run_script(source(
        'device: Device\nvault: Credential = binding(package="com.example")', 'print("MAIN")',
    ), extra_args=[
        "--device-id", "serial", "--device-target", "local", *file_args(path, account="leak"),
    ])
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.vault credential not found for the declared package"
    )
    fake_core.device.type_secret.assert_not_awaited()
    fake_core.device.type.assert_not_awaited()


def test_a_local_factory_is_closed_on_the_runner_loop_after_the_run(
    fake_core, fake_local, run_script
):
    result = run_script(
        source("device: Device", "await ctx.device.tap(1, 2)"),
        extra_args=["--device-target", "local", "--device-id", "emulator-5554"],
    )
    assert result.code == 0, result.err
    assert [name for name, _ in fake_core.events] == ["connect", "device-exit"]
    assert len({id(loop) for _, loop in fake_core.events}) == 1


def test_a_file_credential_and_its_wrapper_hide_values_in_repr(tmp_path):
    from mobilerun_core.domains import FileCredentials

    from mobilerun_functions._internal.runtime.bindings import bind_collection
    from mobilerun_functions._internal.runtime.common import LoopOwner

    path = tmp_path / "credentials.yaml"
    value = "synthetic-credential-for-repr-check"
    path.write_text(json.dumps({"app": {"work": {"password": value}}}))
    path.chmod(0o600)

    async def open_credential():
        store = bind_collection(
            FileCredentials(path), Credential, LoopOwner(), package="app", local=True
        )
        return await store.get("app/work")

    login = asyncio.run(open_credential())
    assert tuple(f.field_type for f in login.info.fields) == ("password",)
    assert value not in repr(login) + repr(vars(login)) + repr(vars(login._resource))


@pytest.mark.parametrize("target", ["cloud", "local"])
def test_an_unreachable_device_fails_before_main_and_closes(
    fake_core, fake_local, run_script, target,
):
    fake_core.device.observe.side_effect = RuntimeError("device unreachable")
    result = run_script(source("device: Device", 'print("MAIN")'), extra_args=[
        "--device-id", "dev-1", "--device-target", target,
    ])
    assert result.code == 1
    assert result.out == ""
    assert result.envelope["error"]["message"] == "NotAvailableError: ctx.device RuntimeError"
    fake_core.device.observe.assert_awaited_once_with(screenshot=False)
    fake_core.device.aclose.assert_awaited_once()
    assert [name for name, _ in fake_core.events][-1] == (
        "exit" if target == "cloud" else "device-exit"
    )
