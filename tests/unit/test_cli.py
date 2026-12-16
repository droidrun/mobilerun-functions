import importlib
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from mobilerun_functions.cli.function.group import function
from mobilerun_functions.function.models import Deployment


def test_missing_python_file_is_not_a_hosted_target(monkeypatch, tmp_path):
    module = importlib.import_module("mobilerun_functions.cli.function.run_command")

    def forbidden():
        pytest.fail("must not access cloud")

    monkeypatch.setattr(module, "FunctionCloudRunner", forbidden)
    result = CliRunner().invoke(function, ["run", str(tmp_path / "missing.py"), "--yes"])
    assert result.exit_code == 2 and "run starts deployed scripts in the cloud" in result.output


def test_local_source_cannot_run(tmp_path):
    path = tmp_path / "pure.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef main(ctx: Context): return 42\n"
    )
    result = CliRunner().invoke(function, ["run", str(path), "--input", "{}"])
    assert result.exit_code == 2 and "deploy first" in result.output


def test_deploy_invalid_script_fails_before_cloud_client(monkeypatch, tmp_path):
    module = importlib.import_module("mobilerun_functions.cli.function.deploy")

    def forbidden():
        pytest.fail("must inspect before creating a cloud client")

    monkeypatch.setattr(module, "FunctionDeployer", forbidden)
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import script, Context\n"
        "@script()\ndef run(ctx: Context, bad: str): pass\n"
    )
    result = CliRunner().invoke(function, ["deploy", str(path), "--yes"])
    assert result.exit_code == 1 and "BaseModel" in result.output


def test_deploy_missing_import_fails_before_cloud_client(monkeypatch, tmp_path):
    module = importlib.import_module("mobilerun_functions.cli.function.deploy")

    def forbidden():
        pytest.fail("must import before creating a cloud client")

    monkeypatch.setattr(module, "FunctionDeployer", forbidden)
    path = tmp_path / "fn.py"
    path.write_text("import nonexistent_mobilerun_test_package\n")
    result = CliRunner().invoke(function, ["deploy", str(path), "--yes"])
    assert result.exit_code == 1 and "ModuleNotFoundError" in result.output


@pytest.fixture
def fake_deployer(monkeypatch):
    class Fake:
        calls = []
        deployment = Deployment(function_id="f1", status="created")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def deploy_app(self, declared, source):
            self.calls.append((declared, source))
            return [self.deployment]

        async def warnings(self, path, declared):
            return []

        async def routine_plan(self, declared):
            return []

        async def list(self, search=None):
            return [SimpleNamespace(id="f1", name="hello")]

        async def delete_schedule(self, name, function_id):
            return None

    for name in ("deploy", "list", "delete"):
        monkeypatch.setattr(
            importlib.import_module(f"mobilerun_functions.cli.function.{name}"),
            "FunctionDeployer",
            Fake,
        )
    deploy_module = importlib.import_module("mobilerun_functions.cli.function.deploy")
    monkeypatch.setattr(
        deploy_module.FunctionEntry,
        "load_functions",
        classmethod(
            lambda cls, path, **kwargs: SimpleNamespace(
                scripts=[
                    SimpleNamespace(
                        deployed_name="hello",
                        declaration=SimpleNamespace(device=None, schedule=None),
                    )
                ]
            )
        ),
    )
    monkeypatch.setattr(
        deploy_module.FunctionEntry,
        "from_function",
        classmethod(lambda cls, fn: SimpleNamespace(inspect=lambda: {})),
    )
    delete_module = importlib.import_module("mobilerun_functions.cli.function.delete")

    class Client:
        compute = SimpleNamespace(functions=SimpleNamespace())

        def __init__(self):
            async def delete(function_id, **kwargs):
                Fake.calls.append(function_id)

            self.compute = SimpleNamespace(functions=SimpleNamespace(delete=delete))

        async def close(self):
            pass

    class Runner:
        async def find_function(self, target):
            return SimpleNamespace(id="f1", name="hello")

        async def aclose(self):
            pass

    monkeypatch.setattr(delete_module, "FunctionCloudRunner", Runner)
    monkeypatch.setattr(delete_module, "cloud_client", lambda: Client())
    return Fake


def test_deploy(fake_deployer, tmp_path):
    path = tmp_path / "hello.py"
    path.write_text("")
    result = CliRunner().invoke(function, ["deploy", str(path), "--yes"])
    assert result.exit_code == 0, result.output
    assert "created" in result.output and "hello" in result.output
    assert len(fake_deployer.calls) == 1


def test_rejected(fake_deployer, tmp_path):
    fake_deployer.deployment = Deployment(function_id="f1", status="rejected", error="bad")
    path = tmp_path / "hello.py"
    path.touch()
    result = CliRunner().invoke(function, ["deploy", str(path), "--yes"])
    assert result.exit_code == 1 and "bad" in result.output


def test_list(fake_deployer):
    result = CliRunner().invoke(function, ["list"])
    assert result.exit_code == 0 and "hello" in result.output


def test_delete_confirm(fake_deployer, monkeypatch):
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: True)
    result = CliRunner().invoke(function, ["delete", "f1"], input="n\n")
    assert not fake_deployer.calls
    assert result.exit_code in (0, 1, 130)


def test_delete_yes(fake_deployer):
    result = CliRunner().invoke(function, ["delete", "f1", "--yes"])
    assert result.exit_code == 0 and fake_deployer.calls == ["f1"]


def test_delete_name_uses_deployed_id_and_deployer_schedule(monkeypatch):
    module = importlib.import_module("mobilerun_functions.cli.function.delete")
    calls = []

    class Runner:
        async def find_function(self, name):
            calls.append(("lookup", name))
            return SimpleNamespace(id="uuid", name="hello")

        async def aclose(self):
            pass

    class Deployer:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def delete_schedule(self, name, function_id):
            calls.append(("schedule", name))

    class Client:
        compute = SimpleNamespace(functions=SimpleNamespace(delete=lambda *a, **k: remove(*a)))

        async def close(self):
            pass

    async def remove(id):
        calls.append(("delete", id))

    monkeypatch.setattr(module, "FunctionCloudRunner", Runner, raising=False)
    monkeypatch.setattr(module, "FunctionDeployer", Deployer)
    monkeypatch.setattr(module, "cloud_client", Client)
    result = CliRunner().invoke(function, ["delete", "hello", "--yes"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [("lookup", "hello"), ("schedule", "hello"), ("delete", "uuid")]


@pytest.mark.parametrize(
    "status,outcome,exit_code", [("done", "succeeded", 0), ("failed", "failed", 1)]
)
def test_hosted_run(monkeypatch, status, outcome, exit_code):
    module = importlib.import_module("mobilerun_functions.cli.function.run_command")
    seen = []

    class FakeCloud:
        async def find_function(self, target):
            seen.append(target)
            return SimpleNamespace(
                id="f1",
                latest_ready_version=1,
                latest_version=SimpleNamespace(
                    version=1, status="ready", input_schema={}, requires=None
                ),
            )

        async def run(self, function_id, inputs, device_id, version):
            seen.append((function_id, inputs, device_id, version))
            return SimpleNamespace(
                status=status, outcome=outcome, result={"answer": 42}, error_code="function_error"
            )

        async def aclose(self):
            pass

    monkeypatch.setattr(module, "FunctionCloudRunner", FakeCloud)
    result = CliRunner().invoke(function, ["run", "remote-name", "--input", '{"x":1}', "--yes"])
    assert result.exit_code == exit_code, (result.output, result.exception)
    assert seen == ["remote-name", ("f1", {"x": 1}, None, 1)]
    assert ("answer" if exit_code == 0 else "function_error") in result.output


def test_hosted_requires_yes(monkeypatch):
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: False)
    result = CliRunner().invoke(function, ["run", "remote-name"])
    assert result.exit_code == 2 and "--yes" in result.output


def test_hosted_declined_before_device_resolution(monkeypatch):
    module = importlib.import_module("mobilerun_functions.cli.function.run_command")
    prompts = importlib.import_module("mobilerun.cli.base.prompts")
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: True)

    class Runner:
        async def find_function(self, target):
            return SimpleNamespace(
                id="f1",
                latest_ready_version=1,
                latest_version=SimpleNamespace(
                    status="ready",
                    version=1,
                    input_schema={},
                    requires=SimpleNamespace(device=True),
                ),
            )

        async def aclose(self):
            pass

    async def decline(*args, **kwargs):
        return False

    def forbidden():
        pytest.fail("resolution must happen after confirmation")

    monkeypatch.setattr(module, "FunctionCloudRunner", Runner)
    monkeypatch.setattr(module, "DeviceResolver", forbidden)
    monkeypatch.setattr(prompts, "confirm_prompt_async", decline)
    result = CliRunner().invoke(function, ["run", "remote", "--input", "{}"])
    assert result.exit_code == 130


def test_interactive_run_selects_deployed_function(monkeypatch):
    module = importlib.import_module("mobilerun_functions.cli.function.run_command")
    prompts = importlib.import_module("mobilerun.cli.base.prompts")
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: True)
    selected = []

    class Deployer:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def list(self):
            return [SimpleNamespace(id="id1", name="hello")]

    async def select(message, choices):
        assert [(choice.value, choice.label) for choice in choices] == [("id1", "hello")]
        return "id1"

    async def hosted(self, ctx, target):
        selected.append(target)

    monkeypatch.setattr(module, "FunctionDeployer", Deployer)
    monkeypatch.setattr(prompts, "select_prompt_async", select)
    monkeypatch.setattr(module.RunCommand, "hosted", hosted)
    result = CliRunner().invoke(function, ["run"])
    assert result.exit_code == 0 and selected == ["id1"]


def test_hosted_interactive_inputs_and_confirm(monkeypatch):
    module = importlib.import_module("mobilerun_functions.cli.function.run_command")
    prompts = importlib.import_module("mobilerun.cli.base.prompts")
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: True)
    seen = []

    class FakeCloud:
        async def find_function(self, target):
            schema = {
                "properties": {
                    "goal": {"type": "string"},
                    "count": {"type": "integer", "default": 2},
                },
                "required": ["goal"],
            }
            return SimpleNamespace(
                id="f1",
                latest_ready_version=1,
                latest_version=SimpleNamespace(
                    version=1,
                    status="ready",
                    input_schema=schema,
                    requires=SimpleNamespace(device=True),
                ),
            )

        async def run(self, function_id, inputs, device_id, version):
            seen.append((inputs, device_id))
            return SimpleNamespace(status="done", outcome="succeeded", result="ok", error_code=None)

        async def aclose(self):
            pass

    async def text(message, **kwargs):
        return {"goal": "hi", "count": "2", "Cloud device ID": "d1"}[message]

    async def confirm(*args, **kwargs):
        return True

    monkeypatch.setattr(module, "FunctionCloudRunner", FakeCloud)
    monkeypatch.setattr(prompts, "text_prompt_async", text)
    monkeypatch.setattr(prompts, "confirm_prompt_async", confirm)
    result = CliRunner().invoke(function, ["run", "remote", "--device", "d1"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert seen == [({"goal": "hi", "count": 2}, "d1")]


def test_hosted_interrupt_offers_cancel(monkeypatch):
    import asyncio

    module = importlib.import_module("mobilerun_functions.cli.function.run_command")
    prompts = importlib.import_module("mobilerun.cli.base.prompts")
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: True)
    seen = []

    class FakeCloud:
        run_id = "run1"

        async def find_function(self, target):
            return SimpleNamespace(
                id="f1",
                latest_ready_version=1,
                latest_version=SimpleNamespace(
                    version=1, status="ready", input_schema={}, requires=None
                ),
            )

        async def run(self, *args):
            raise asyncio.CancelledError

        async def cancel(self):
            seen.append("cancel")

        async def aclose(self):
            seen.append("close")

    async def confirm(message, **kwargs):
        assert "run1" in message
        return True

    monkeypatch.setattr(module, "FunctionCloudRunner", FakeCloud)
    monkeypatch.setattr(prompts, "confirm_prompt_async", confirm)
    with pytest.raises(asyncio.CancelledError):
        CliRunner().invoke(function, ["run", "remote", "--input", "{}", "--yes"])
    assert seen == ["cancel", "close"]


def test_delete_refuses_without_confirmation(fake_deployer, monkeypatch):
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: False)
    result = CliRunner().invoke(function, ["delete", "f1"])
    assert result.exit_code == 1 and "--yes" in result.output
    assert not fake_deployer.calls


def test_missing_credentials_are_reported_without_secrets(monkeypatch):
    module = importlib.import_module("mobilerun_functions.cli.function.list")

    class NoCredentials:
        def __init__(self):
            raise TypeError("secret-value")

    monkeypatch.setattr(module, "FunctionDeployer", NoCredentials)
    result = CliRunner().invoke(function, ["list"])
    assert result.exit_code == 1 and "MOBILERUN_API_KEY" in result.output
    assert "secret-value" not in result.output


@pytest.mark.parametrize("command", ["list", "deploy", "delete", "delete-select"])
def test_missing_login_has_actionable_message(monkeypatch, tmp_path, command):
    from mobilerun.errors.cloud import CloudAuthRequired

    module_name = "delete" if command == "delete-select" else command
    module = importlib.import_module(f"mobilerun_functions.cli.function.{module_name}")

    def no_credentials():
        raise CloudAuthRequired(code="credentials_required")

    monkeypatch.setattr(module, "FunctionDeployer", no_credentials)
    if command == "delete":
        monkeypatch.setattr(module, "FunctionCloudRunner", no_credentials)
    monkeypatch.setattr(
        "mobilerun.cli.base.menu.is_interactive", lambda: command == "delete-select"
    )
    path = tmp_path / "fn.py"
    path.touch()
    args = {
        "list": ["list"],
        "deploy": ["deploy", str(path), "--yes"],
        "delete": ["delete", "f1", "--yes"],
        "delete-select": ["delete"],
    }[command]
    result = CliRunner().invoke(function, args)
    assert result.exit_code == 1, (result.output, result.exception)
    assert "Not logged in. Run `mobilerun account login` or set MOBILERUN_API_KEY." in result.output


def test_rejected_credentials_have_actionable_message(monkeypatch):
    import httpx
    from mobilerun_sdk import AuthenticationError

    module = importlib.import_module("mobilerun_functions.cli.function.list")

    def rejected():
        response = httpx.Response(401, request=httpx.Request("GET", "https://example.test"))
        raise AuthenticationError("rejected", response=response, body=None)

    monkeypatch.setattr(module, "FunctionDeployer", rejected)
    result = CliRunner().invoke(function, ["list"])
    assert result.exit_code == 1, (result.output, result.exception)
    assert "mobilerun account login" in result.output and "MOBILERUN_API_KEY" in result.output


def test_menu_choices(monkeypatch, fake_deployer):
    menu = importlib.import_module("mobilerun.cli.base.menu")
    monkeypatch.setattr(menu, "is_interactive", lambda: True)
    seen = []

    def select(message, choices, **kwargs):
        seen.extend(choice.value for choice in choices)
        return "list"

    monkeypatch.setattr(menu, "select_prompt", select)
    result = CliRunner().invoke(function, [])
    assert result.exit_code == 0, (result.output, result.exception)
    assert {"run", "deploy", "list", "delete"} <= set(seen)
    assert "hello" in result.output


def test_interactive_deploy(monkeypatch, fake_deployer, tmp_path):
    prompts = importlib.import_module("mobilerun.cli.base.prompts")
    menu = importlib.import_module("mobilerun.cli.base.menu")
    monkeypatch.setattr(menu, "is_interactive", lambda: True)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "hello.py"
    path.touch()
    monkeypatch.setattr(prompts, "text_prompt", lambda message, **kw: kw["default"])

    async def text(message, **kw):
        return kw["default"]

    monkeypatch.setattr(prompts, "text_prompt_async", text)

    async def confirm(*args, **kwargs):
        return True

    monkeypatch.setattr(prompts, "confirm_prompt_async", confirm)
    result = CliRunner().invoke(function, ["deploy"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert len(fake_deployer.calls) == 1


def test_deploy_requires_confirmation_noninteractive(fake_deployer, tmp_path, monkeypatch):
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: False)
    path = tmp_path / "fn.py"
    path.touch()
    result = CliRunner().invoke(function, ["deploy", str(path)])
    assert result.exit_code == 2 and "--yes" in result.output
    assert not fake_deployer.calls


def test_deploy_declined_does_not_write(fake_deployer, tmp_path, monkeypatch):
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: True)
    prompts = importlib.import_module("mobilerun.cli.base.prompts")

    async def confirm(*args, **kwargs):
        return False

    monkeypatch.setattr(prompts, "confirm_prompt_async", confirm)
    path = tmp_path / "fn.py"
    path.touch()
    result = CliRunner().invoke(function, ["deploy", str(path)])
    assert not fake_deployer.calls
    assert result.exit_code == 130


def test_interactive_delete(monkeypatch, fake_deployer):
    menu = importlib.import_module("mobilerun.cli.base.menu")
    prompts = importlib.import_module("mobilerun.cli.base.prompts")
    monkeypatch.setattr(menu, "is_interactive", lambda: True)

    async def select(message, choices, **kwargs):
        assert [(c.value, c.label) for c in choices] == [("f1", "hello")]
        return "f1"

    monkeypatch.setattr(prompts, "select_prompt_async", select)
    monkeypatch.setattr("click.confirm", lambda *a, **k: True)

    async def confirm(*args, **kwargs):
        return False

    monkeypatch.setattr(prompts, "confirm_prompt_async", confirm)
    result = CliRunner().invoke(function, ["delete"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert fake_deployer.calls == ["f1"]


@pytest.mark.parametrize("command", ["run", "deploy", "delete"])
def test_missing_argument_noninteractive(command, monkeypatch):
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: False)
    result = CliRunner().invoke(function, [command])
    assert result.exit_code == 2 and "Missing argument" in result.output


def test_deploy_app_prints_plan_and_all_results(monkeypatch, tmp_path):
    module = importlib.import_module("mobilerun_functions.cli.function.deploy")
    seen = []
    declaration = SimpleNamespace(
        device=object(), schedule=SimpleNamespace(expression="0 9 * * *", timezone="UTC")
    )
    functions = [SimpleNamespace(deployed_name="shop-search", declaration=declaration)]

    class Entry:
        @classmethod
        def load_functions(cls, path, **kwargs):
            return SimpleNamespace(scripts=functions)

        @classmethod
        def from_function(cls, fn):
            return SimpleNamespace(inspect=lambda: {})

    class Deployer:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def warnings(self, path, declared):
            return []

        async def routine_plan(self, declared):
            return []

        async def deploy_app(self, declared, source):
            seen.append((declared, source))
            return [
                SimpleNamespace(
                    status="created", device_id="d1", routine_id="r1", error=None, warning=None
                )
            ]

    monkeypatch.setattr(module, "FunctionEntry", Entry, raising=False)
    monkeypatch.setattr(module, "FunctionDeployer", Deployer)
    path = tmp_path / "app.py"
    path.touch()
    result = CliRunner().invoke(function, ["deploy", str(path), "--yes"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert all(
        value in result.output
        for value in ("shop-search", "0 9 * * *", "phone", "created", "d1", "r1")
    )
    assert seen == [(functions, "")]


def test_hosted_missing_phone_reports_remedy(monkeypatch):
    module = importlib.import_module("mobilerun_functions.cli.function.run_command")

    class Resolver:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def resolve(self, spec):
            from mobilerun_functions.errors import DeviceUnavailableError

            raise DeviceUnavailableError("No matching device; pass --device ID")

    class Cloud:
        async def device_spec(self, function_id, version):
            from mobilerun_functions import Device

            return Device()

        async def find_function(self, target):
            return SimpleNamespace(
                id="f1",
                name="shop-search",
                latest_ready_version=1,
                latest_version=SimpleNamespace(
                    version=1,
                    status="ready",
                    input_schema={},
                    requires=SimpleNamespace(device=True),
                ),
            )

        async def aclose(self):
            pass

    monkeypatch.setattr(module, "DeviceResolver", Resolver, raising=False)
    monkeypatch.setattr(module, "FunctionCloudRunner", Cloud)
    result = CliRunner().invoke(function, ["run", "shop-search", "--yes"])
    assert result.exit_code == 1 and "No matching device; pass --device ID" in result.output


def test_hosted_uses_ready_version_and_deployed_device_spec(monkeypatch):
    from mobilerun_functions import Device

    module = importlib.import_module("mobilerun_functions.cli.function.run_command")
    calls = []

    class Cloud:
        async def find_function(self, target):
            return SimpleNamespace(
                id="f1",
                latest_ready_version=2,
                latest_version=SimpleNamespace(version=3, status="rejected"),
            )

        async def version(self, function_id, version):
            calls.append(("version", version))
            return SimpleNamespace(input_schema={}, requires=SimpleNamespace(device=True))

        async def device_spec(self, function_id, version):
            calls.append(("source", version))
            return Device(os="ios", country="DE")

        async def run(self, function_id, inputs, device_id, version):
            calls.append(("run", device_id, version))
            return SimpleNamespace(status="done", outcome="succeeded", result="ok")

        async def aclose(self):
            pass

    class Resolver:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def resolve(self, spec):
            calls.append(("resolve", spec))
            return "d1"

    monkeypatch.setattr(module, "FunctionCloudRunner", Cloud)
    monkeypatch.setattr(module, "DeviceResolver", Resolver)
    result = CliRunner().invoke(function, ["run", "example", "--yes", "--input", "{}"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [
        ("version", 2),
        ("source", 2),
        ("resolve", Device(os="ios", country="DE")),
        ("run", "d1", 2),
    ]


def test_hosted_missing_device_marker_requires_explicit_id(monkeypatch):
    module = importlib.import_module("mobilerun_functions.cli.function.run_command")

    class Cloud:
        async def find_function(self, target):
            return SimpleNamespace(
                id="f1",
                latest_ready_version=1,
                latest_version=SimpleNamespace(
                    version=1, input_schema={}, requires=SimpleNamespace(device=True)
                ),
            )

        async def device_spec(self, function_id, version):
            return None

        async def aclose(self):
            pass

    monkeypatch.setattr(module, "FunctionCloudRunner", Cloud)
    result = CliRunner().invoke(function, ["run", "example", "--yes", "--input", "{}"])
    assert result.exit_code == 1 and "pass --device ID" in result.output


def test_deploy_displays_plan_warnings(fake_deployer, tmp_path):
    async def warnings(self, path, declared):
        return ["hello already exists (deployed from another file?) — will be updated"]

    fake_deployer.warnings = warnings
    path = tmp_path / "hello.py"
    path.touch()
    result = CliRunner().invoke(function, ["deploy", str(path), "--yes"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert "hello already exists" in result.output
    assert result.output.index("hello already exists") < result.output.index("FUNCTION\tSTATUS")
