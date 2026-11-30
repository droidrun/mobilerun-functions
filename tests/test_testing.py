"""Fake adapters run a script without network, a device or credentials."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import Any

import pytest

from mobilerun_functions import Context, Device, Mailbox, Proxy, RunInfo
from mobilerun_functions.runner import RunnerFault
from mobilerun_functions.testing import FakeDevice, FakeMailbox, FakeProxy, run_script

EXAMPLE = Path(__file__).parent.parent / "examples" / "bindings.py"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a fake-adapter run must not open a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    for name in ("MOBILERUN_API_KEY", "MOBILERUN_CLOUD_API_KEY", "MOBILERUN_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


class FakeCredentials:
    def __init__(self) -> None:
        self.typed: list[str] = []

    async def list(self) -> list[dict[str, Any]]:
        return []

    async def type_field(self, device: Any, field: str, *, name: str | None = None) -> None:
        self.typed.append(field)


class FakeTasks:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def run(self, task: str, *, device: Any, output: Any = None, **kwargs: Any) -> Any:
        self.asked.append(task)
        confirmed = output(confirmed=True) if output is not None else None
        return type("Result", (), {"success": True, "output": confirmed})()


class FakeAI:
    base_url = "https://ai.example.test"
    api_key = "fake-key"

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
    device, mailbox, credentials, tasks = FakeDevice(), FakeMailbox(codes=["424242"]), \
        FakeCredentials(), FakeTasks()
    envelope = run_script(
        EXAMPLE, {"package": "com.example.app"},
        device=device, credentials=credentials, mailbox=mailbox, proxy=FakeProxy(),
        tasks=tasks, ai=FakeAI(),
    )
    assert envelope["ok"] is True, envelope
    assert envelope["result"] == {"success": True}
    assert device.calls == [
        ("start_app", ("com.example.app", None)),
        ("input_text", ("424242", False, False, 0)),
    ]
    assert credentials.typed == ["password"]
    assert len(tasks.asked) == 2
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
