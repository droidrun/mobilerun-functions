"""Offline checks for the copy-pasteable function examples."""

import importlib
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from mobilerun_core import AsyncDevice

from mobilerun_functions.function.entry import FunctionEntry
from mobilerun_functions.function.runner import FunctionRunner

DEMO = Path(__file__).parents[2] / "examples"
CASES = [
    ("hello.py", None, False),
    ("device_read_screen.py", None, True),
    ("signup_mailbox.py", None, False),
    ("many_accounts.py", None, False),
    ("login_credential.py", None, True),
    ("tasks_step.py", None, True),
    ("open_app.py", None, True),
    ("screenshot.py", None, True),
    ("typed_io.py", None, False),
    ("agent_task.py", None, True),
    ("with_extension.py", None, True),
    ("multi_extension.py", None, True),
    ("shopping_app.py", "search", True),
    ("shopping_app.py", "price_check", True),
    ("shopping_app.py", "summarize", False),
]


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("demo tests must not connect to the network")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)


def schema_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from schema_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from schema_keys(child)


@pytest.mark.parametrize(("filename", "entrypoint", "device"), CASES)
def test_inspection(filename, entrypoint, device, tmp_path):
    path = DEMO / filename
    if entrypoint:
        path = tmp_path / filename
        source = (DEMO / filename).read_text()
        path.write_text(source + f'\n__mobilerun_entry__ = "{entrypoint}"\n')
    inspected = FunctionEntry.from_file(path).inspect()
    assert inspected["ok"] is True
    assert inspected["requires"]["device"] is device
    if entrypoint:
        assert inspected["entrypoint"] == entrypoint
    for schema in (inspected["inputSchema"], inspected["outputSchema"]):
        assert not {"title", "$ref"}.intersection(schema_keys(schema))


def test_scheduled_webhook_declaration(monkeypatch):
    monkeypatch.syspath_prepend(str(DEMO))
    shopping = importlib.import_module("shopping_app")
    assert shopping.price_check.declaration.webhook.id == "replace-with-your-endpoint-id"


def test_many_accounts_inspection_reports_first_mailbox_label():
    requires = FunctionEntry.from_file(DEMO / "many_accounts.py").inspect()["requires"]
    assert requires["mailbox"] is True
    assert requires["mailboxLabel"] == "work"


@pytest.mark.parametrize(
    "filename", ["login_credential.py", "with_extension.py", "multi_extension.py"]
)
def test_credential_example_inspects_without_login(filename, monkeypatch, tmp_path):
    import json
    import subprocess
    import sys

    monkeypatch.delenv("MOBILERUN_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("MOBILERUN_USER_CONFIG_DIR", str(tmp_path / "config"))
    result = subprocess.run(
        [sys.executable, "-m", "mobilerun_functions", "inspect", str(DEMO / filename)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout
    assert json.loads(result.stdout)["ok"] is True


@pytest.mark.parametrize("filename", ["login_credential", "with_extension", "multi_extension"])
async def test_credential_examples_pass_vault_to_operator_and_close(filename, monkeypatch):
    monkeypatch.syspath_prepend(str(DEMO))
    module = importlib.import_module(filename)
    events = []

    class Vault:
        async def list(self, *args):
            events.append("list")

        async def close(self):
            events.append("close")

    class Operator:
        def __init__(self, *, extensions):
            assert len(extensions) == 1 and isinstance(extensions[0], Vault)

        async def do(self, device, goal, *, max_steps):
            events.append("do")
            return SimpleNamespace(success=True, answer="ok", task_id="task")

    class Resource:
        address = "test@example.com"
        phone_number = "+15555550100"

        def __await__(self):
            async def ready():
                return self

            return ready().__await__()

    class Device:
        async def start_app(self, package):
            pass

    resource = Resource()
    ctx = SimpleNamespace(device=Device(), extension=lambda kind: resource)
    monkeypatch.setattr(module, "CloudCredentials", Vault)
    monkeypatch.setattr(module, "CloudAgentOperator", Operator)
    await getattr(module, filename).fn(ctx, module.Input())
    assert events == ["list", "do", "close"]


async def test_hello_runs_without_device(monkeypatch):
    monkeypatch.syspath_prepend(str(DEMO))
    hello = importlib.import_module("hello")
    result = await FunctionRunner(FunctionEntry.from_function(hello.hello)).run({"name": "Ada"})
    assert result.result == {"message": "Hello, Ada!"}


async def test_open_app_runs_with_fake_device(monkeypatch):
    class FakeDevice:
        async def start_app(self, app_id):
            assert app_id == "com.android.settings"
            return "started"

        async def observe(self):
            return SimpleNamespace(focused_app="com.android.settings")

    monkeypatch.syspath_prepend(str(DEMO))
    open_app = importlib.import_module("open_app")
    result = await FunctionRunner(FunctionEntry.from_function(open_app.open_app)).run(
        {}, device=cast(AsyncDevice, FakeDevice())
    )
    assert result.result == {"foreground_app": "com.android.settings"}


async def test_typed_io_runs_without_device(monkeypatch):
    monkeypatch.syspath_prepend(str(DEMO))
    typed_io = importlib.import_module("typed_io")
    result = await FunctionRunner(FunctionEntry.from_function(typed_io.greet)).run(
        {"name": "Ada", "excited": True}
    )
    assert result.result == {"message": "Hello, Ada!"}


async def test_shopping_summary_runs_without_device(monkeypatch):
    monkeypatch.syspath_prepend(str(DEMO))
    shopping = importlib.import_module("shopping_app")
    result = await FunctionRunner(FunctionEntry.from_function(shopping.summarize)).run(
        {"product": "coffee", "price": "$5"}
    )
    assert result.result == {"summary": "coffee: $5"}


async def test_read_screen_runs_with_fake_device(monkeypatch):
    class FakeDevice:
        async def observe(self, *, screenshot):
            assert screenshot is False
            return SimpleNamespace(
                elements=[SimpleNamespace(text="Settings"), SimpleNamespace(text="")]
            )

    monkeypatch.syspath_prepend(str(DEMO))
    example = importlib.import_module("device_read_screen")
    result = await FunctionRunner(FunctionEntry.from_function(example.read_screen)).run(
        {}, device=cast(AsyncDevice, FakeDevice())
    )
    assert result.result == {"texts": ["Settings"]}


def test_every_example_has_an_inspection_case():
    assert {path.name for path in DEMO.glob("*.py")} == {case[0] for case in CASES}


@pytest.mark.parametrize("filename", sorted({case[0] for case in CASES}))
def test_inspect_cli(filename):
    import json
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-m", "mobilerun_functions", "inspect", str(DEMO / filename)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["ok"] is True
