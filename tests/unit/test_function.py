import pytest
from pydantic import BaseModel

from mobilerun_functions import Context, Device, script
from mobilerun_functions.errors import ScriptRunError


@pytest.mark.parametrize("found", [None, "building"])
async def test_remote_requires_ready_deployment_before_resolving_device(monkeypatch, found):
    from types import SimpleNamespace

    from mobilerun_functions.errors import FunctionsError
    from mobilerun_functions.function import device_resolver
    from mobilerun_functions.function import script as function_module

    class Runner:
        async def find_function(self, name):
            return (
                None
                if found is None
                else SimpleNamespace(
                    latest_ready_version=None, latest_version=SimpleNamespace(status=found)
                )
            )

        async def aclose(self):
            pass

    class Resolver:
        def __init__(self):
            pytest.fail("device resolution must not happen")

    monkeypatch.setattr(function_module, "FunctionCloudRunner", Runner)
    monkeypatch.setattr(device_resolver, "DeviceResolver", Resolver)

    @script(device=Device())
    def prices(ctx: Context):
        pass

    with pytest.raises(FunctionsError, match="isn't deployed or has no ready version"):
        await prices.start()


async def test_direct_call_has_no_local_method():
    @script()
    async def prices(ctx: Context, query: str) -> str:
        return query

    assert await prices(None, "tv") == "tv"
    assert not hasattr(prices, "local")


async def test_start_uses_previous_ready_version(monkeypatch):
    from types import SimpleNamespace

    from mobilerun_functions.function import script as function_module

    class Runner:
        async def find_function(self, name):
            return SimpleNamespace(
                id="id",
                latest_ready_version=2,
                latest_version=SimpleNamespace(version=3, status="rejected"),
            )

        async def run(self, function_id, inputs, device_id, version):
            assert version == 2
            return SimpleNamespace(status="done", outcome="succeeded", result="ok")

        async def version(self, function_id, version):
            assert (function_id, version) == ("id", 2)
            return SimpleNamespace(requires=None)

        async def aclose(self):
            pass

    monkeypatch.setattr(function_module, "FunctionCloudRunner", Runner)

    @script()
    def example(ctx: Context):
        pass

    assert await example.start() == "ok"


@pytest.mark.parametrize("device", [None, Device(country="DE")])
async def test_remote_resolves_deployed_function(monkeypatch, device):
    from types import SimpleNamespace

    from mobilerun_functions.function import device_resolver
    from mobilerun_functions.function import script as function_module

    calls = []

    class Resolver:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def resolve(self, spec):
            calls.append(spec)
            return "phone"

    class Runner:
        async def find_function(self, name):
            assert name == "prices"
            return SimpleNamespace(
                id="id",
                latest_ready_version=3,
                latest_version=SimpleNamespace(
                    status="ready", version=3, requires=SimpleNamespace(device=device is not None)
                ),
            )

        async def device_spec(self, function_id, version):
            return device

        async def run(self, function_id, inputs, device_id, version):
            assert (function_id, inputs, device_id, version) == (
                "id",
                {"query": "tv"},
                "phone" if device else None,
                3,
            )
            return SimpleNamespace(status="done", outcome="succeeded", result=42)

        async def aclose(self):
            calls.append("closed")

    monkeypatch.setattr(device_resolver, "DeviceResolver", Resolver)
    monkeypatch.setattr(function_module, "FunctionCloudRunner", Runner)

    class Input(BaseModel):
        query: str

    @script(device=device)
    def prices(ctx: Context, inp: Input):
        pass

    assert await prices.start(query="tv") == 42
    assert calls == ([device, "closed"] if device else ["closed"])


async def test_remote_failure_raises_function_error_and_closes(monkeypatch):
    from types import SimpleNamespace

    from mobilerun_functions.function import script as function_module

    closed = []

    class Runner:
        async def find_function(self, name):
            return SimpleNamespace(
                id="id",
                latest_ready_version=1,
                latest_version=SimpleNamespace(status="ready", version=1, requires=None),
            )

        async def run(self, *args):
            return SimpleNamespace(status="done", outcome="failed", error_code="run_failed")

        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(function_module, "FunctionCloudRunner", Runner)

    @script()
    def prices(ctx: Context):
        pass

    with pytest.raises(ScriptRunError) as error:
        await prices.start()
    assert error.value.code == "run_failed"
    assert closed == [True]


def test_function_declaration_and_name_validation():
    @script(device=Device(country="DE"))
    async def find_prices(ctx: Context, query: str):
        return query

    assert find_prices.deployed_name == "find-prices"
    assert find_prices.declaration.device.country == "DE"
    with pytest.raises(ValueError, match="Script name"):
        script(name="bad name")(find_prices.fn)


def test_explicit_function_name_is_normalized():
    @script(name="custom_name")
    def prices(ctx: Context):
        pass

    assert prices.deployed_name == "custom-name"
