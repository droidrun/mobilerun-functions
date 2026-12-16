import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import mobilerun_core
import pytest

from mobilerun_functions.cli.worker.main import _gate, main

FIXTURES = Path(__file__).parents[1] / "fixtures"


def test_gate_approves_identifier_install_without_reinstall():
    asyncio.run(
        _gate(
            "device.install_app",
            {
                "device_id": "d",
                "source": mobilerun_core.AppIdentity("com.example.app"),
                "reinstall": False,
                "grant_permissions": True,
            },
        )
    )


@pytest.mark.parametrize("reinstall", [True, 0, 1, None, "false"])
def test_gate_denies_identifier_install_unless_reinstall_is_false(reinstall):
    with pytest.raises(mobilerun_core.hitl.HitlDenied):
        asyncio.run(
            _gate(
                "device.install_app",
                {
                    "source": mobilerun_core.AppIdentity("com.example.app"),
                    "reinstall": reinstall,
                },
            )
        )


@pytest.mark.parametrize(
    "install_args",
    [
        {"source": "/tmp/app.apk", "reinstall": False},
        {"source": Path("/tmp/app.apk"), "reinstall": False},
        {"source": SimpleNamespace(app_id="com.example.app"), "reinstall": False},
        {"reinstall": False},
        {"source": mobilerun_core.AppIdentity("com.example.app")},
    ],
)
def test_gate_denies_local_or_incomplete_install(install_args):
    with pytest.raises(mobilerun_core.hitl.HitlDenied):
        asyncio.run(_gate("device.install_app", install_args))


@pytest.mark.parametrize(
    "action",
    [
        "device.uninstall_app",
        "device.stop_app",
        "device.delete_file",
        "device.set_proxy",
        "device.clear_proxy",
        "device.set_location",
        "device.set_locale",
        "device.set_timezone",
        "device.portal_maintenance",
        "device.other",
    ],
)
def test_gate_denies_other_actions_with_approval_reason(action):
    with pytest.raises(mobilerun_core.hitl.HitlDenied) as exc:
        asyncio.run(
            _gate(
                action,
                {
                    "source": mobilerun_core.AppIdentity("com.example.app"),
                    "reinstall": False,
                    "clear_data": True,
                },
            )
        )
    assert "tap_element" in str(exc.value)
    assert "AppIdentity" in str(exc.value)
    assert "without reinstall" in str(exc.value)


def args(tmp_path, name="pure_main.py", content='{"goal":"hello"}'):
    inp = tmp_path / "input.json"
    inp.write_text(content)
    result = tmp_path / "result.json"
    return [
        "run",
        str(FIXTURES / name),
        "--input-file",
        str(inp),
        "--result-file",
        str(result),
        "--run-id",
        "x",
        "--attempt",
        "1",
        "--mode",
        "live",
        "--state-file",
        str(tmp_path / "state"),
        "--dataset-file",
        str(tmp_path / "dataset"),
    ], result


def test_worker_success(tmp_path):
    argv, result = args(tmp_path)
    assert main(argv) == 0
    assert json.loads(result.read_text())["result"] == {"goal": "hello"}


@pytest.mark.parametrize(
    ("name", "content", "code", "error"),
    [
        ("pure_main.py", "{}", 2, "invalid_input"),
        ("no_main.py", "{}", 3, None),
        ("pure_main.py", "{", 64, None),
        ("raises_main.py", "{}", 1, "run_failed"),
    ],
)
def test_worker_errors(tmp_path, name, content, code, error):
    argv, result = args(tmp_path, name, content)
    assert main(argv) == code
    if error:
        assert json.loads(result.read_text())["error"]["code"] == error
    else:
        assert not result.exists()


def test_unknown_flag(tmp_path):
    argv, result = args(tmp_path)
    assert main(argv + ["--unknown"]) == 64
    assert not result.exists()


def test_inspect_stdout(capsys):
    assert main(["inspect", str(FIXTURES / "prints_main.py")]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["ok"]
    assert "import output" in captured.err


def test_subprocess(tmp_path):
    argv, result = args(tmp_path)
    completed = subprocess.run(
        [sys.executable, "-m", "mobilerun_functions", *argv], capture_output=True, text=True
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(result.read_text())["ok"]


def test_device_lifecycle_and_gate(tmp_path, monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            seen["closed"] = True

        async def connect(self, device_id, **kwargs):
            seen["connect"] = (device_id, kwargs)
            return object()

    monkeypatch.setattr(mobilerun_core, "AsyncMobilerun", Fake)
    argv, result = args(tmp_path, "device_main.py")
    assert main(argv + ["--device-id", "d"]) == 0
    assert json.loads(result.read_text())["ok"]
    assert seen["closed"] and seen["connect"] == ("d", {"backend": "cloud", "humanize": False})
    import asyncio

    async def check_gate():
        await seen["hitl_gate"]("device.tap_element", {})
        with pytest.raises(mobilerun_core.hitl.HitlDenied):
            await seen["hitl_gate"]("device.other", {})

    asyncio.run(check_gate())


def test_import_failure_redacted(tmp_path, capsys):
    path = tmp_path / "bad.py"
    path.write_text('raise RuntimeError("SECRET_IMPORT")\n')
    assert main(["inspect", str(path)]) == 3
    out = capsys.readouterr().out
    assert "SECRET_IMPORT" not in out
    assert json.loads(out)["error"]["message"] == "failed to import bad.py: RuntimeError"


def test_schema_failure_returns_three(tmp_path, capsys):
    path = tmp_path / "bad.py"
    path.write_text(
        "from mobilerun_functions import Context, Device, script\n"
        "class Bad: pass\n@script(device=Device())\ndef main(ctx: Context, x: Bad): pass\n"
    )
    assert main(["inspect", str(path)]) == 3
    assert not json.loads(capsys.readouterr().out)["ok"]
    argv, result = args(tmp_path)
    argv[1] = str(path)
    assert main(argv) == 3
    assert not result.exists()


def test_device_connect_failure(tmp_path, monkeypatch):
    class Fake:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def connect(self, *args, **kwargs):
            raise RuntimeError("SECRET_CONNECT")

    monkeypatch.setattr(mobilerun_core, "AsyncMobilerun", Fake)
    argv, result = args(tmp_path, "device_main.py")
    assert main(argv + ["--device-id", "d"]) == 1
    envelope = result.read_text()
    assert json.loads(envelope)["error"]["code"] == "device_connect_failed"
    assert "SECRET_CONNECT" not in envelope


def test_unwritable_result(tmp_path):
    argv, result = args(tmp_path)
    argv[argv.index("--result-file") + 1] = str(tmp_path / "missing" / "result.json")
    assert main(argv) == 64
    assert not result.exists()


@pytest.mark.parametrize(
    ("flag", "value"), [("--attempt", "0"), ("--attempt", "abc"), ("--mode", "run")]
)
def test_invalid_worker_arguments(tmp_path, flag, value):
    argv, result = args(tmp_path)
    argv[argv.index(flag) + 1] = value
    assert main(argv) == 64
    assert not result.exists()


@pytest.mark.parametrize("value", ["float('nan')", "float('inf')"])
def test_nonfinite_result_rejected(tmp_path, value):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        f"@script()\ndef main(ctx: Context): return {value}\n"
    )
    argv, result = args(tmp_path, content="{}")
    argv[1] = str(path)
    assert main(argv) == 1
    assert json.loads(result.read_text())["error"]["code"] == "invalid_output"


def test_nonfinite_default_invalid_entry(tmp_path, capsys):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "from pydantic import BaseModel\nclass Input(BaseModel):\n x: float = float('nan')\n"
        "@script()\ndef main(ctx: Context, inp: Input): pass\n"
    )
    assert main(["inspect", str(path)]) == 3
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_entry"


def test_worker_passes_run_id_to_runner(tmp_path, monkeypatch):
    import importlib

    module = importlib.import_module("mobilerun_functions.cli.worker.main")
    actual = module.FunctionRunner
    seen = []

    class Runner(actual):
        def __init__(self, entry, **kwargs):
            seen.append(kwargs)
            super().__init__(entry, **kwargs)

    monkeypatch.setattr(module, "FunctionRunner", Runner)
    argv, _ = args(tmp_path)
    argv[argv.index("--run-id") + 1] = "run-from-argv"
    assert main(argv) == 0
    assert seen[0]["run_id"] == "run-from-argv"


def test_close_failure_subprocess_redacts_secret(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "import socket\n"
        "def blocked(*args, **kwargs): raise RuntimeError('network blocked')\n"
        "socket.socket.connect = blocked\nsocket.socket.connect_ex = blocked\n"
        "from mobilerun_functions import Context, script\n"
        "from mobilerun.core.extensions import Extension\n"
        "class E(Extension):\n"
        " async def close(self): raise ValueError('SENTINEL_SECRET')\n"
        "@script(extensions=[E()])\nasync def run(ctx: Context): return 1\n"
    )
    argv, result = args(tmp_path, content="{}")
    argv[1] = str(path)
    completed = subprocess.run(
        [sys.executable, "-m", "mobilerun_functions", *argv], capture_output=True, text=True
    )
    assert completed.returncode == 1
    assert result.exists()
    assert "SENTINEL_SECRET" not in completed.stdout + completed.stderr + result.read_text()
    assert "Traceback" not in completed.stderr
    assert json.loads(result.read_text())["error"]["message"] == "extension E failed to close"


def test_validator_typeerror_writes_failure_envelope(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "from pydantic import BaseModel, field_validator\n"
        'class Input(BaseModel):\n x: int\n @field_validator("x")\n @classmethod\n'
        ' def broken(cls, value): raise TypeError("SECRET")\n'
        "@script()\ndef main(ctx: Context, inp: Input): return 1\n"
    )
    argv, result = args(tmp_path, content='{"x":1}')
    argv[1] = str(path)
    assert main(argv) == 1
    assert json.loads(result.read_text())["error"]["code"] == "run_failed"
    assert "SECRET" not in result.read_text()


def test_system_exit_writes_failure_envelope(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n@script()\n"
        "def main(ctx: Context): raise SystemExit(0)\n"
    )
    argv, result = args(tmp_path, content="{}")
    argv[1] = str(path)
    assert main(argv) == 1
    assert json.loads(result.read_text())["error"]["code"] == "run_failed"


def test_invalid_input_precedes_connection(tmp_path, monkeypatch):
    class Fake:
        def __init__(self, **kwargs):
            raise AssertionError("must not connect")

    monkeypatch.setattr(mobilerun_core, "AsyncMobilerun", Fake)
    argv, result = args(tmp_path, "device_main.py", "{}")
    assert main(argv + ["--device-id", "d"]) == 2
    assert json.loads(result.read_text())["error"]["code"] == "invalid_input"


def test_hosted_endpoint_available_during_import(tmp_path, monkeypatch):
    monkeypatch.setenv("MOBILERUN_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("MOBILERUN_API_KEY", "fake-key")
    monkeypatch.delenv("MOBILERUN_CLOUD_BASE_URL", raising=False)
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "from mobilerun.config.settings import Settings\ns = Settings()\n@script()\n"
        "def main(ctx: Context):\n"
        " return [s.MOBILERUN_CLOUD_BASE_URL, s.MOBILERUN_API_KEY.get_secret_value()]\n"
    )
    argv, result = args(tmp_path, content="{}")
    argv[1] = str(path)
    assert main(argv) == 0
    assert json.loads(result.read_text())["result"] == ["https://example.invalid/v1", "fake-key"]


async def test_identifier_install_reaches_transport_and_reinstall_is_denied(monkeypatch):
    import httpx

    requests = []

    async def send(self, request, **kwargs):
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/devices/dev-1"):
            data = {"id": "dev-1", "platform": "android", "state": "ready"}
        elif request.url.path.endswith("/capabilities"):
            data = {"capabilities": {"proxy": False}, "deviceType": "emulated"}
        elif request.url.path.endswith("/apps/installs"):
            count = sum(path.endswith("/apps/installs") for _, path in requests)
            data = {
                "installs": []
                if count == 1
                else [
                    {
                        "appId": "com.example.app",
                        "platform": "android",
                        "status": "succeeded",
                        "startedAt": "2026-01-01T00:00:00Z",
                        "updatedAt": "2026-01-01T00:00:01Z",
                    }
                ]
            }
        elif request.method == "GET" and request.url.path.endswith("/apps"):
            data = [
                {
                    "packageName": "com.example.app",
                    "label": "Example",
                    "isSystemApp": False,
                    "versionCode": 7,
                    "versionName": "1.2",
                }
            ]
        else:
            data = {}
        return httpx.Response(200, json=data, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    async with mobilerun_core.AsyncMobilerun(
        bearer="fake", base_url="https://example.invalid/v1", hitl_gate=_gate
    ) as client:
        device = await client.connect("dev-1", backend="cloud", humanize=False)
        await device.install_app(mobilerun_core.AppIdentity("com.example.app"))
        assert any(method == "POST" and path.endswith("/apps") for method, path in requests)
        before = list(requests)
        with pytest.raises(mobilerun_core.hitl.HitlDenied):
            await device.install_app(mobilerun_core.AppIdentity("com.example.app"), reinstall=True)
        assert requests == before


def test_system_exit_during_extension_close_writes_failure(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "from mobilerun.core.extensions import Extension\n"
        "class E(Extension):\n async def close(self): raise SystemExit(0)\n"
        "@script(extensions=[E()])\nasync def main(ctx: Context): return 1\n"
    )
    argv, result = args(tmp_path, content="{}")
    argv[1] = str(path)
    assert main(argv) == 1
    assert json.loads(result.read_text())["error"]["code"] == "run_failed"


@pytest.mark.parametrize("bad_input", [True, False])
def test_early_device_failure_closes_extensions(tmp_path, monkeypatch, bad_input):
    marker = tmp_path / "closed"
    path = tmp_path / "entry.py"
    path.write_text(
        "from pathlib import Path\nfrom mobilerun_functions import Context, Device, script\n"
        "from mobilerun.core.extensions import Extension\nfrom pydantic import BaseModel\n"
        "class Input(BaseModel):\n value: int\n"
        "class E(Extension):\n async def close(self): Path(" + repr(str(marker)) + ").touch()\n"
        "@script(device=Device(), extensions=[E()])\n"
        "async def main(ctx: Context, inp: Input): return 1\n"
    )

    class Fake:
        def __init__(self, **kwargs):
            if bad_input:
                raise AssertionError("must not connect")
            raise RuntimeError("connect failure")

    monkeypatch.setattr(mobilerun_core, "AsyncMobilerun", Fake)
    argv, result = args(tmp_path, content="{}" if bad_input else '{"value": 1}')
    argv[1] = str(path)
    assert main(argv + ["--device-id", "d"]) == (2 if bad_input else 1)
    assert marker.exists()
    assert json.loads(result.read_text())["error"]["code"] == (
        "invalid_input" if bad_input else "device_connect_failed"
    )


@pytest.mark.parametrize("command", ["inspect", "run"])
@pytest.mark.parametrize("exit_value", [0, "SECRET"])
def test_import_system_exit_is_invalid_entry(tmp_path, capsys, command, exit_value):
    path = tmp_path / "entry.py"
    path.write_text(f"raise SystemExit({exit_value!r})\n")
    argv, result = args(tmp_path, content="{}")
    argv[1] = str(path)
    assert main(["inspect", str(path)] if command == "inspect" else argv) == 3
    captured = capsys.readouterr()
    assert "SECRET" not in captured.out + captured.err
    if command == "inspect":
        assert json.loads(captured.out)["ok"] is False
    assert not result.exists()


def test_hosted_base_url_overrides_framework_url(tmp_path, monkeypatch):
    monkeypatch.setenv("MOBILERUN_BASE_URL", "https://hosted.invalid/v1")
    monkeypatch.setenv("MOBILERUN_CLOUD_BASE_URL", "https://wrong.invalid/v1")
    path = tmp_path / "entry.py"
    path.write_text(
        "import os\nfrom mobilerun_functions import Context, script\n"
        '@script()\ndef main(ctx: Context): return os.environ["MOBILERUN_CLOUD_BASE_URL"]\n'
    )
    argv, result = args(tmp_path, content="{}")
    argv[1] = str(path)
    assert main(argv) == 0
    assert json.loads(result.read_text())["result"] == "https://hosted.invalid/v1"


def test_result_file_uses_compact_utf8_at_size_boundary(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        '@script()\ndef main(ctx: Context): return "é" * 262143\n'
    )
    argv, result = args(tmp_path, content="{}")
    argv[1] = str(path)
    assert main(argv) == 0
    prefix = b'{"ok":true,"outcome":"succeeded","result":'
    assert result.read_bytes() == prefix + b'"' + "é".encode() * 262143 + b'"}'
    assert len(result.read_bytes()) == len(prefix) + 524288 + 1
