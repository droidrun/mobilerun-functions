import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from mobilerun_functions.function.cloud_runner import FunctionCloudRunner


@pytest.fixture
def sdk():
    functions = NS(list=AsyncMock(), retrieve=AsyncMock(), runs=NS(create=AsyncMock()))
    runs = NS(retrieve=AsyncMock(), cancel=AsyncMock())
    sdk = NS(compute=NS(functions=functions, runs=runs), close=AsyncMock())
    sdk.with_options = lambda **kw: sdk
    return sdk


async def test_resolve_name_and_id(sdk):
    item = NS(id="id1", name="hello")
    sdk.compute.functions.list.return_value = NS(
        data=NS(items=[item], pagination=NS(has_next=False))
    )
    sdk.compute.functions.retrieve.return_value = NS(data=item)
    runner = FunctionCloudRunner(sdk)
    assert (await runner.find_function("hello")).id == "id1"
    target = "827088eb-1111-4111-8111-111111111111"
    await runner.find_function(target)
    sdk.compute.functions.retrieve.assert_awaited_once_with(target)
    await runner.aclose()
    sdk.close.assert_not_awaited()


async def test_find_missing_function_returns_none(sdk):
    sdk.compute.functions.list.return_value = NS(data=NS(items=[], pagination=NS(has_next=False)))
    assert await FunctionCloudRunner(sdk).find_function("missing") is None


async def test_run_success_and_failure(sdk):
    sdk.compute.functions.runs.create.return_value = NS(data=NS(id="r1", status="running"))
    sdk.compute.runs.retrieve.return_value = NS(
        data=NS(status="done", outcome="succeeded", result={"ok": True})
    )
    runner = FunctionCloudRunner(sdk, poll_seconds=0)
    result = await runner.run("id1", {"x": 1}, "d1", 4)
    assert result.result == {"ok": True}
    assert sdk.compute.functions.runs.create.await_args.kwargs["device_id"] == "d1"
    sdk.compute.runs.retrieve.return_value = NS(
        data=NS(status="failed", outcome="failed", error_code="function_error")
    )
    assert (await runner.run("id1", {}, None, 4)).error_code == "function_error"


async def test_timeout(sdk):
    sdk.compute.functions.runs.create.return_value = NS(data=NS(id="r1", status="running"))

    async def slow(*args, **kwargs):
        await asyncio.sleep(10)

    sdk.compute.runs.retrieve.side_effect = slow
    with pytest.raises(TimeoutError):
        await FunctionCloudRunner(sdk, timeout_seconds=0.01).run("id1", {}, None, 4)


async def test_owned_client_closed(monkeypatch, sdk):
    monkeypatch.setattr(
        __import__("mobilerun_functions.function.cloud_runner", fromlist=["cloud_client"]),
        "cloud_client",
        lambda: sdk,
    )
    await FunctionCloudRunner().aclose()
    sdk.close.assert_awaited_once()


async def test_cancel(sdk):
    runner = FunctionCloudRunner(sdk)
    runner.run_id = "run1"
    await runner.cancel()
    assert sdk.compute.runs.cancel.await_args.args == ("run1",)


async def test_device_spec_parses_source_without_executing(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from mobilerun_functions.function.cloud_runner import FunctionCloudRunner
    from mobilerun_functions.function.models.device import Device

    sentinel = tmp_path / "executed"
    source = (
        f"open({str(sentinel)!r}, 'w').write('bad')\n"
        "__mobilerun_device__ = {'os': 'ios', 'country': 'DE'}\n"
    )
    functions = SimpleNamespace(
        source=AsyncMock(return_value=SimpleNamespace(data=SimpleNamespace(source=source)))
    )
    client = SimpleNamespace(compute=SimpleNamespace(functions=functions))
    assert await FunctionCloudRunner(client).device_spec("id", 2) == Device(os="ios", country="DE")
    assert not sentinel.exists()


async def test_device_spec_malformed_is_clear():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from mobilerun_functions.errors import FunctionsError
    from mobilerun_functions.function.cloud_runner import FunctionCloudRunner

    functions = SimpleNamespace(
        source=AsyncMock(
            return_value=SimpleNamespace(
                data=SimpleNamespace(source="__mobilerun_device__ = malicious()")
            )
        )
    )
    client = SimpleNamespace(compute=SimpleNamespace(functions=functions))
    with pytest.raises(FunctionsError, match="Invalid deployed device specification"):
        await FunctionCloudRunner(client).device_spec("id", 2)
