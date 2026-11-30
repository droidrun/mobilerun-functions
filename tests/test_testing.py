"""Fake adapters run a script without network, a device or credentials."""

from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from mobilerun_functions import Context, Device, Mailbox, Proxy, RunInfo
from mobilerun_functions.errors import NotAvailableError
from mobilerun_functions.runner import RunnerFault
from mobilerun_functions.testing import (
    FakeAI,
    FakeCredentials,
    FakeDevice,
    FakeMailbox,
    FakeProxy,
    FakeTasks,
    run_script,
)

EXAMPLE = Path(__file__).parent.parent / "examples" / "bindings.py"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a fake-adapter run must not open a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    for name in ("MOBILERUN_API_KEY", "MOBILERUN_CLOUD_API_KEY", "MOBILERUN_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


class ChatFakeAI(FakeAI):
    """The example calls the OpenAI client; this one answers without a network."""

    def openai(self) -> Any:
        reply = type("Reply", (), {"choices": [type("C", (), {
            "message": type("M", (), {"content": "hello"})()
        })()]})()

        async def create(**kwargs: Any) -> Any:
            return reply

        completions = type("Completions", (), {"create": staticmethod(create)})()
        return type("Client", (), {
            "chat": type("Chat", (), {"completions": completions})()
        })()


def test_the_example_script_runs_entirely_on_fakes():
    device, mailbox = FakeDevice(), FakeMailbox(codes=["424242"])
    credentials = FakeCredentials({"com.example.app": {"login": {"password": "s3cret"}}})
    tasks = FakeTasks(output={"confirmed": True})
    envelope = run_script(
        EXAMPLE, {"package": "com.example.app"},
        device=device, credentials=credentials, mailbox=mailbox, proxy=FakeProxy(),
        tasks=tasks, ai=ChatFakeAI(),
    )
    assert envelope["ok"] is True, envelope
    assert envelope["result"] == {"success": True}
    assert device.calls == [
        ("start_app", ("com.example.app", None)),
        ("input_text", ("424242", False, False, 0)),
    ]
    assert credentials.typed == [("com.example.app", "login", "password")]
    assert [call["task"] for call in tasks.calls][0] == "Focus the password field"
    assert len(tasks.calls) == 2
    assert mailbox.waits and mailbox.waits[0]["sender"] is None


class Ctx(Context):
    device: Device
    mailbox: Mailbox
    proxy: Proxy


def test_a_context_takes_ports_for_direct_calls():
    mailbox, proxy = FakeMailbox("a@example.test", ["1234"]), FakeProxy({"connected": False})
    ctx = Ctx(RunInfo(), device=FakeDevice(), mailbox=mailbox, proxy=proxy)

    async def use() -> tuple[str | None, str, dict[str, Any]]:
        return ctx.mailbox.address, await ctx.mailbox.wait_for_code(), await ctx.proxy.status()

    assert asyncio.run(use()) == ("a@example.test", "1234", {"connected": False})


def test_a_context_refuses_a_port_it_does_not_declare():
    with pytest.raises(TypeError, match=r"\['tasks'\]"):
        Ctx(RunInfo(), tasks=object())
    with pytest.raises(TypeError, match=r"\['mailbox'\]"):
        Context(RunInfo(), mailbox=FakeMailbox())


def test_run_script_refuses_a_port_the_script_does_not_declare(tmp_path):
    script_file = tmp_path / "device_only.py"
    script_file.write_text(
        "from pydantic import BaseModel\n"
        "from mobilerun_functions import Context, Device, script\n"
        "class Input(BaseModel):\n    pass\n"
        "class Ctx(Context):\n    device: Device\n"
        "@script\nasync def main(input: Input, ctx: Ctx) -> None:\n    pass\n"
    )
    with pytest.raises(RunnerFault, match=r"\['mailbox'\]"):
        run_script(script_file, {}, device=FakeDevice(), mailbox=FakeMailbox())


def test_a_fake_mailbox_times_out_when_no_code_is_queued():
    with pytest.raises(TimeoutError):
        asyncio.run(FakeMailbox().wait_for_code())


def test_a_provided_port_skips_resolution_of_its_own_binding_only(tmp_path):
    script_file = tmp_path / "partial.py"
    script_file.write_text(
        "from pydantic import BaseModel\n"
        "from mobilerun_functions import Context, Mailbox, Proxy, Device, script\n"
        "class Input(BaseModel):\n    pass\n"
        "class Ctx(Context):\n    device: Device\n    mailbox: Mailbox\n"
        "@script\nasync def main(input: Input, ctx: Ctx) -> None:\n    pass\n"
    )
    envelope = run_script(script_file, {}, mailbox=FakeMailbox())
    # The device was not provided, so it is resolved as in a local run and fails offline.
    assert envelope["ok"] is False
    assert envelope["error"]["message"].startswith("NotAvailableError: ctx.device")


def test_fake_credentials_list_fields_without_values_and_record_typing():
    credentials = FakeCredentials({"com.a": {"main": {"user": "ada", "password": "s3cret"}}})
    listed = asyncio.run(credentials.list())
    assert listed == [{"package": "com.a", "name": "main", "fields": ["user", "password"]}]
    assert "s3cret" not in repr(listed) and "ada" not in repr(listed)
    assert asyncio.run(credentials.type_field(FakeDevice(), "password", name="main")) is None
    assert credentials.typed == [("com.a", "main", "password")]
    assert "s3cret" not in repr(credentials.typed)


def test_fake_credentials_refuse_an_unknown_field_or_name():
    credentials = FakeCredentials({"com.a": {"main": {"user": "ada"}}})
    for field, name in (("password", None), ("user", "other")):
        with pytest.raises(NotAvailableError, match="field not found"):
            asyncio.run(credentials.type_field(FakeDevice(), field, name=name))
    assert credentials.typed == []


class Confirmation(BaseModel):
    confirmed: bool


def test_fake_tasks_honour_the_output_model_and_record_calls():
    device = FakeDevice()
    tasks = FakeTasks(answer="ok", output={"confirmed": True}, steps=3)
    result = asyncio.run(tasks.run("check", device=device, output=Confirmation, max_steps=5))
    assert result.success is True and result.answer == "ok" and result.steps == 3
    assert result.output == Confirmation(confirmed=True)
    assert tasks.calls == [
        {"task": "check", "device": device, "output": Confirmation, "max_steps": 5, "timeout": None}
    ]


def test_fake_tasks_validate_output_and_accept_a_model_instance():
    bad = FakeTasks(output={"confirmed": "not a bool"})
    with pytest.raises(ValidationError):
        asyncio.run(bad.run("x", device=FakeDevice(), output=Confirmation))
    good = FakeTasks(output=Confirmation(confirmed=False))
    result = asyncio.run(good.run("x", device=FakeDevice(), output=Confirmation))
    assert result.output == Confirmation(confirmed=False)


def test_fake_tasks_without_output_or_on_failure():
    plain = asyncio.run(FakeTasks().run("x", device=FakeDevice()))
    assert plain.success is True and plain.output is None
    with pytest.raises(ValueError, match="no `output` configured"):
        asyncio.run(FakeTasks().run("x", device=FakeDevice(), output=Confirmation))
    failed = asyncio.run(
        FakeTasks(success=False).run("x", device=FakeDevice(), output=Confirmation)
    )
    assert failed.success is False and failed.output is None


def test_fake_ai_has_placeholder_settings_and_a_client_when_openai_is_installed():
    ai = FakeAI()
    assert ai.base_url and ai.api_key
    assert asyncio.run(_client_base_url(ai)).startswith(ai.base_url.rstrip("/"))


async def _client_base_url(ai: FakeAI) -> str:
    client = ai.openai()
    try:
        return str(client.base_url)
    finally:
        await client.close()


def test_fake_ai_openai_errors_clearly_without_the_package(monkeypatch):
    monkeypatch.setitem(sys.modules, "openai", None)
    with pytest.raises(NotAvailableError, match=r"mobilerun-functions\[ai\]"):
        FakeAI().openai()


BARE_SCRIPT_SOURCE = """
from pydantic import BaseModel
from mobilerun_functions import (
    AI, Context, Credentials, Device, Mailbox, Proxy, Tasks, binding, script
)
class Input(BaseModel):
    pass
class Ctx(Context):
    device: Device
    credentials: Credentials = binding(package="com.a")
    mailbox: Mailbox
    proxy: Proxy
    tasks: Tasks
    ai: AI
@script
async def main(input: Input, ctx: Ctx) -> None:
    await ctx.device.input_text(await ctx.mailbox.wait_for_code())
    await ctx.credentials.type_field(ctx.device, "f")
    await ctx.tasks.run("t", device=ctx.device)
    await ctx.proxy.status()
    assert ctx.ai.base_url
"""


def test_testing_imports_and_runs_on_a_bare_install(tmp_path):
    """With the sdk, core and openai blocked, the fakes path must still import and run."""
    BARE_SCRIPT = tmp_path / "bare.py"
    BARE_SCRIPT.write_text(BARE_SCRIPT_SOURCE)
    code = f"""
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in ("mobilerun_sdk", "mobilerun_core", "openai", "yaml"):
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0, Block())
from mobilerun_functions.testing import (
    FakeAI, FakeCredentials, FakeDevice, FakeMailbox, FakeProxy, FakeTasks, run_script)
envelope = run_script(
    {str(BARE_SCRIPT)!r}, {{}}, device=FakeDevice(), mailbox=FakeMailbox(codes=["1"]),
    credentials=FakeCredentials({{"com.a": {{"m": {{"f": "v"}}}}}}), tasks=FakeTasks(),
    proxy=FakeProxy(), ai=FakeAI())
assert envelope["ok"] is True, envelope
assert not [m for m in sys.modules if m.split(".")[0] in ("mobilerun_sdk", "mobilerun_core")]
"""
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
