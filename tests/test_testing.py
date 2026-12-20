"""Fake adapters run a script without network, a device or credentials."""

from __future__ import annotations

import asyncio
import importlib.util
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, call

import pytest
from mobilerun_core import Device, ProxyStatus
from native_core import real_observation, spec_device
from pydantic import BaseModel, ValidationError

from mobilerun_functions import Context, Mailbox, NotAvailableError, RunInfo, wait_or_stop
from mobilerun_functions._internal.run.runner import RunnerFault
from mobilerun_functions.testing import (
    FakeAI,
    FakeCredential,
    FakeMailbox,
    FakeTasks,
    run_script,
)

EXAMPLE = Path(__file__).parent.parent / "examples" / "bindings.py"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a fake-adapter run must not open a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    for name in ("MOBILERUN_API_KEY", "MOBILERUN_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


class ChatFakeAI(FakeAI):
    """The example calls the OpenAI client; this one answers without a network."""

    def openai(self) -> Any:
        reply = type("Reply", (), {"choices": [type("C", (), {
            "message": type("M", (), {"content": "hello"})()
        })()]})()

        client = AsyncMock()
        client.__aenter__.return_value = client
        client.chat.completions.create.return_value = reply
        return client


@pytest.fixture
def password_screen():
    node = {
        "boundsInScreen": {"bottom": 10, "left": 0, "right": 10, "top": 0},
        "className": "android.widget.EditText", "text": "Password", "isClickable": True,
        "isEnabled": True, "packageName": "com.example.app",
    }
    return real_observation({
        "a11y_tree": node, "phone_state": {"packageName": "com.example.app"},
    })


def test_the_example_script_runs_entirely_on_fakes(password_screen):
    device, mailbox = spec_device(), FakeMailbox(codes=["424242"])
    device.observe.return_value = password_screen
    credentials = FakeCredential("com.example.app", "login", ["password"])
    calls = []
    read_value = credentials._read_value

    async def tap(element):
        calls.append("tap")

    async def type_password(field, app=None):
        calls.append("type_field")
        return await read_value(field, app)

    device.tap_element.side_effect = tap
    credentials._read_value = type_password
    tasks = FakeTasks(output={"confirmed": True})
    envelope = run_script(
        EXAMPLE, {"package": "com.example.app"},
        device=device, credentials=credentials, mailbox=mailbox,
        tasks=tasks, ai=ChatFakeAI(),
    )
    assert envelope["ok"] is True, envelope
    assert envelope["result"] == {"success": True}
    device.start_app.assert_awaited_once_with("com.example.app")
    device.type.assert_awaited_once_with("424242")
    assert credentials.typed == [("com.example.app", "login", "password")]
    # the script reads the screen once; the fake credential reads the foreground app once
    assert device.observe.await_args_list == [call(screenshot=False)] * 2
    device.tap_element.assert_awaited_once_with(password_screen.elements[0])
    assert calls == ["tap", "type_field"]
    assert [call["task"] for call in tasks.calls] == [
        "Check whether the confirmation completed successfully",
    ]
    assert mailbox.waits and isinstance(
        mailbox.waits[0]["sender"], __import__("mobilerun_sdk").Omit
    )


def load_example() -> Any:
    spec = importlib.util.spec_from_file_location("bindings_example", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_example_main_awaits_every_fake_when_called_directly(password_screen):
    example = load_example()
    device = spec_device()
    device.observe.return_value = password_screen
    credentials = FakeCredential("com.example.app", "login", ["password"])
    tasks = FakeTasks(output={"confirmed": True})
    mailbox = FakeMailbox(codes=["424242"])
    ctx = example.Ctx(
        RunInfo(), device=device, credentials=credentials, mailbox=mailbox,
        tasks=tasks, ai=ChatFakeAI(),
    )
    output = asyncio.run(example.main(example.Input(), ctx))
    assert output == example.Output(success=True)
    device.start_app.assert_awaited_once_with("com.example.app")
    device.type.assert_awaited_once_with("424242")
    assert credentials.typed == [("com.example.app", "login", "password")]
    assert [call["task"] for call in tasks.calls] == [
        "Check whether the confirmation completed successfully",
    ]
    assert all(call["device_id"] == device.id for call in tasks.calls)
    assert isinstance(mailbox.waits[0]["sender"], __import__("mobilerun_sdk").Omit)


class Ctx(Context):
    device: Device
    mailbox: Mailbox


def test_a_context_takes_ports_for_direct_calls():
    mailbox = FakeMailbox("a@example.test", ["1234"])
    device = spec_device()
    device.proxy_status.return_value = ProxyStatus(False, None, None)
    ctx = Ctx(RunInfo(), device=device, mailbox=mailbox)

    async def use() -> tuple[str | None, str, bool]:
        return (
            ctx.mailbox.address,
            (await ctx.mailbox.wait_for_otp()).code,
            (await ctx.device.proxy_status()).connected,
        )

    assert asyncio.run(use()) == ("a@example.test", "1234", False)


def test_a_context_refuses_a_port_it_does_not_declare():
    with pytest.raises(TypeError, match=r"\['tasks'\]"):
        Ctx(RunInfo(), tasks=object())
    with pytest.raises(TypeError, match=r"\['mailbox'\]"):
        Context(RunInfo(), mailbox=FakeMailbox())


def test_run_script_refuses_a_port_the_script_does_not_declare(tmp_path):
    script_file = tmp_path / "device_only.py"
    script_file.write_text(
        "from pydantic import BaseModel\n"
        "from mobilerun_core import Device\n"
        "from mobilerun_functions import wait_or_stop, Context, script\n"
        "class Input(BaseModel):\n    pass\n"
        "class Ctx(Context):\n    device: Device\n"
        "@script\nasync def main(input: Input, ctx: Ctx) -> None:\n    pass\n"
    )
    with pytest.raises(RunnerFault, match=r"\['mailbox'\]"):
        run_script(
            script_file, {}, device=spec_device(), mailbox=FakeMailbox()
        )


def test_a_fake_mailbox_times_out_when_no_code_is_queued():
    with pytest.raises(TimeoutError):
        asyncio.run(FakeMailbox().wait_for_otp())


def test_a_provided_port_skips_resolution_of_its_own_binding_only(tmp_path):
    script_file = tmp_path / "partial.py"
    script_file.write_text(
        "from pydantic import BaseModel\n"
        "from mobilerun_core import Device\n"
        "from mobilerun_functions import wait_or_stop, Context, Mailbox, script\n"
        "class Input(BaseModel):\n    pass\n"
        "class Ctx(Context):\n    device: Device\n    mailbox: Mailbox\n"
        "@script\nasync def main(input: Input, ctx: Ctx) -> None:\n    pass\n"
    )
    envelope = run_script(script_file, {}, mailbox=FakeMailbox())
    # The device was not provided, so it is resolved as in a local run and fails offline.
    assert envelope["ok"] is False
    assert envelope["error"]["message"].startswith("NotAvailableError: ctx.device")


class Confirmation(BaseModel):
    confirmed: bool


def test_fake_tasks_preserve_owner_status_and_caller_validates_output():
    async def run(output):
        task = await FakeTasks(output=output).run(device_id="dev-1", task="x",
                                                 output_schema=Confirmation)
        return await wait_or_stop(task)
    bad = asyncio.run(run({"confirmed": "not a bool"}))
    assert bad.status == "completed"
    with pytest.raises(ValidationError):
        Confirmation.model_validate(bad.output)
    good = asyncio.run(run({"confirmed": False}))
    assert Confirmation.model_validate(good.output) == Confirmation(confirmed=False)


def test_fake_tasks_without_output_or_on_failure():
    async def run(**options):
        task = await FakeTasks(**options).run(device_id="dev-1", task="x")
        return await wait_or_stop(task)
    plain = asyncio.run(run())
    assert plain.status == "completed" and plain.output is None
    failed = asyncio.run(run(status="failed"))
    assert failed.status == "failed" and failed.output is None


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
from mobilerun_functions import AI, Context, Credentials, Mailbox, binding, script
class Input(BaseModel):
    pass
class Ctx(Context):
    credentials: Credentials = binding(package="com.a")
    mailbox: Mailbox
    ai: AI
@script
async def main(input: Input, ctx: Ctx) -> None:
    (await ctx.mailbox.wait_for_otp()).code
    assert ([item async for item in ctx.credentials.list()])[0].info.credential_name == "m"
    assert ctx.ai.base_url
"""


def test_testing_imports_and_runs_on_a_base_install(tmp_path):
    """The base install includes core; without openai, YAML and the local backend, fakes run."""
    BARE_SCRIPT = tmp_path / "bare.py"
    BARE_SCRIPT.write_text(BARE_SCRIPT_SOURCE)
    code = f"""
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in ("mobilerun_core_local", "openai", "yaml"):
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0, Block())
from mobilerun_functions.testing import (
    FakeAI, FakeCredential, FakeCredentials, FakeMailbox, FakeTasks, run_script)
envelope = run_script(
    {str(BARE_SCRIPT)!r}, {{}}, mailbox=FakeMailbox(codes=["1"]),
    credentials=FakeCredentials([FakeCredential("com.a", "m", ["f"])]), ai=FakeAI())
assert envelope["ok"] is True, envelope
"""
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


OBSERVE_SCRIPT = """
from mobilerun_core import {annotation}
from pydantic import BaseModel
from mobilerun_functions import wait_or_stop, Context, script
class Input(BaseModel):
    pass
class Output(BaseModel):
    tapped: str
class Ctx(Context):
    device: {annotation}
@script
async def main(input: Input, ctx: Ctx) -> Output:
    observation = await ctx.device.observe(screenshot=False)
    (button,) = observation.find_nodes(text="Continue")
    await ctx.device.tap_element(button)
    return Output(tapped=button.text)
"""


@pytest.mark.parametrize("annotation", ["Device", "AsyncDevice"])
def test_a_script_reads_typed_observations_from_a_spec_mock_device(tmp_path, annotation):
    node = {
        "boundsInScreen": {"bottom": 10, "left": 0, "right": 10, "top": 0},
        "className": "android.widget.Button", "text": "Continue", "isClickable": True,
        "isEnabled": True, "packageName": "com.example",
    }
    phone_state = {"packageName": "com.example"}
    observation = real_observation({"a11y_tree": node, "phone_state": phone_state})
    device = spec_device()
    device.observe.return_value = observation
    script_file = tmp_path / "observe.py"
    script_file.write_text(OBSERVE_SCRIPT.format(annotation=annotation))
    envelope = run_script(script_file, {}, device=device)
    assert envelope["result"] == {"tapped": "Continue"}
    device.observe.assert_awaited_once_with(screenshot=False)
    (tapped,), _ = device.tap_element.await_args
    assert tapped.text == "Continue"


def test_run_script_injects_lists_by_slot_name(write_script):
    from test_bindings import source

    script = write_script(source(
        'accounts: list[Credential] = binding(package="app")\npool: list[Mailbox]',
        'assert ctx.accounts[0].info.credential_name == "work"\n'
        '    assert (await ctx.pool[0].wait_for_otp()).code == "01"',
    ))
    result = run_script(
        script, accounts=[FakeCredential("app", "work", ["password"])],
        pool=[FakeMailbox(codes=["01"])],
    )
    assert result["ok"] is True


def test_the_core_fake_device_runs_in_a_script_through_run_script(tmp_path):
    from mobilerun_functions.testing import FakeDevice

    script_file = tmp_path / "tap.py"
    script_file.write_text(
        "from mobilerun_core import Device\n"
        "from pydantic import BaseModel\n"
        "from mobilerun_functions import wait_or_stop, Context, script\n"
        "class Input(BaseModel):\n    pass\n"
        "class Ctx(Context):\n    device: Device\n"
        "@script\nasync def main(input: Input, ctx: Ctx) -> None:\n"
        "    await ctx.device.tap(1, 2)\n"
    )
    device = FakeDevice.build("fake-1")
    envelope = run_script(script_file, {}, device=device)
    assert envelope["ok"] is True
    assert device.calls == [("tap", 1, 2)]
