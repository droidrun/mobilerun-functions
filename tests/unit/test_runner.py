from pathlib import Path

import pytest

from mobilerun_functions.errors import InputError
from mobilerun_functions.function.entry import FunctionEntry
from mobilerun_functions.function.runner import FunctionRunner

FIXTURES = Path(__file__).parents[1] / "fixtures"


async def test_device_success_and_required():
    runner = FunctionRunner(FunctionEntry.from_file(FIXTURES / "device_main.py"))
    assert (await runner.run({"goal": "hi"})).error.code == "device_required"
    result = await runner.run({"goal": "hi"}, object())
    assert result.result == {"goal": "hi", "max_steps": 10, "device": True}
    with pytest.raises(InputError):
        await runner.run({})


@pytest.mark.parametrize(
    ("name", "code"), [("raises_main.py", "run_failed"), ("bad_output_main.py", "invalid_output")]
)
async def test_failures(name, code):
    result = await FunctionRunner(FunctionEntry.from_file(FIXTURES / name)).run({})
    assert result.error.code == code


@pytest.mark.parametrize("name", ["sync_main.py", "pure_main.py"])
async def test_pure_functions(name):
    result = await FunctionRunner(FunctionEntry.from_file(FIXTURES / name)).run(
        {"goal": "hi"}, object()
    )
    assert result.result == {"goal": "hi"}


async def test_secret_diagnostics_and_output_validation(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, Device, script\n"
        "from pydantic import BaseModel\nclass Input(BaseModel):\n value: int\n"
        "@script()\ndef main(ctx: Context, inp: Input) -> int:\n"
        ' raise RuntimeError("SECRET_EXCEPTION")\n'
    )
    runner = FunctionRunner(FunctionEntry.from_file(path))
    with pytest.raises(InputError) as error:
        await runner.run({"value": "SECRET_INPUT"})
    assert "SECRET_INPUT" not in str(error.value)
    result = await runner.run({"value": 1})
    assert result.error.message == "main raised RuntimeError"
    path.write_text(
        "from mobilerun_functions import Context, Device, script\n"
        '@script()\ndef main(ctx: Context) -> int:\n return "wrong"\n'
    )
    result = await FunctionRunner(FunctionEntry.from_file(path)).run({})
    assert result.error.code == "invalid_output"
    assert "wrong" not in result.error.message


async def test_context_and_cleanup(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text("""from mobilerun_functions import Context, Device, script
from mobilerun.core.extensions import Extension
from pydantic import BaseModel
class Input(BaseModel):
    value: int
class Tracked(Extension):
    async def close(self): self.closed = True
ext = Tracked()
@script(extensions=[ext])
async def run(ctx: Context, inp: Input):
    assert ctx.extension(Tracked) is ext
    return inp.value
""")
    entry = FunctionEntry.from_file(path)
    result = await FunctionRunner(entry).run({"value": 4})
    assert result.result == 4
    assert entry.declaration.extensions[0].closed


@pytest.mark.parametrize("fail", [False, True])
async def test_cloud_operator_filter_and_cleanup(tmp_path, fail):
    path = tmp_path / "entry.py"
    path.write_text("""from mobilerun_functions import Context, Device, script
from mobilerun.core.extensions import Extension
from pydantic import BaseModel
class Input(BaseModel):
    fail: bool
class Native(Extension):
    cloud_native = True
    async def close(self): self.closed = True
class Local(Extension):
    async def close(self): self.closed = True
native, local = Native(), Local()
@script(extensions=[native, local])
async def run(ctx: Context, inp: Input):
    assert ctx.operator.extensions == (native,)
    if inp.fail: raise ValueError("secret")
    return True
""")
    entry = FunctionEntry.from_file(path)
    result = await FunctionRunner(entry).run({"fail": fail})
    assert result.ok is not fail
    assert all(ext.closed for ext in entry.declaration.extensions)


@pytest.mark.parametrize("cancel", [False, True])
async def test_all_extensions_closed_on_failure_or_cancel(tmp_path, cancel):
    import asyncio

    path = tmp_path / "entry.py"
    path.write_text(
        """from mobilerun_functions import Context, script
from mobilerun.core.extensions import Extension
import asyncio
class First(Extension):
    async def close(self):
        self.closed = True
        raise asyncio.CancelledError() if CANCEL else RuntimeError("failed close")
class Second(Extension):
    async def close(self): self.closed = True
first, second = First(), Second()
@script(extensions=[first, second])
async def run(ctx: Context): return 1
""".replace("CANCEL", repr(cancel))
    )
    entry = FunctionEntry.from_file(path)
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await FunctionRunner(entry).run({})
    else:
        result = await FunctionRunner(entry).run({})
        assert result.error.message == "extension First failed to close"
    assert all(ext.closed for ext in entry.declaration.extensions)


async def test_extensions_not_reused(tmp_path):
    from mobilerun_functions.errors import FunctionsError

    path = tmp_path / "entry.py"
    path.write_text("""from mobilerun_functions import Context, script
from mobilerun.core.extensions import Extension
class E(Extension):
    async def close(self): pass
@script(extensions=[E()])
async def run(ctx: Context): return 1
""")
    entry = FunctionEntry.from_file(path)
    assert (await FunctionRunner(entry).run({})).ok
    with pytest.raises(FunctionsError, match="already used and closed"):
        await FunctionRunner(entry).run({})


async def test_task_cancelled_during_first_close_finishes_remaining_closes(tmp_path):
    import asyncio

    path = tmp_path / "entry.py"
    path.write_text("""from mobilerun_functions import Context, script
from mobilerun.core.extensions import Extension
import asyncio
started = asyncio.Event()
class First(Extension):
    async def close(self):
        started.set()
        await asyncio.Event().wait()
class Second(Extension):
    async def close(self): self.closed = True
first, second = First(), Second()
@script(extensions=[first, second])
async def run(ctx: Context): return 1
""")
    entry = FunctionEntry.from_file(path)
    task = asyncio.create_task(FunctionRunner(entry).run({}))
    first, second = entry.declaration.extensions
    await first.close.__globals__["started"].wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert second.closed


async def test_context_files_rejected_without_cloud_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "entry.py"
    path.write_text("""from mobilerun_functions import Context, script
@script()
async def report(ctx: Context):
    file = await ctx.files.upload("report.txt", b"hello")
    return {"id": file.id, "path": str(file.path)}
""")
    result = await FunctionRunner(FunctionEntry.from_file(path)).run({})
    assert not result.ok
    assert result.error.code == "run_failed"
    assert not (tmp_path / "runs").exists()


async def test_hosted_run_uses_run_id_and_credentials(tmp_path, monkeypatch):
    import importlib

    module = importlib.import_module("mobilerun_functions.function.runner")

    seen = []

    class FakeFiles:
        def __init__(self, run_id, key, url):
            seen.append((run_id, key, url))

        async def upload(self, name, data, *, mime_type=None):
            return "attached"

    monkeypatch.setattr(module, "HostedFiles", FakeFiles)
    monkeypatch.setenv("MOBILERUN_API_KEY", "fake-key")
    monkeypatch.setenv("MOBILERUN_BASE_URL", "https://example.invalid")
    path = tmp_path / "entry.py"
    path.write_text("""from mobilerun_functions import Context, script
@script()
async def report(ctx: Context): return await ctx.files.upload("x", b"a")
""")
    result = await FunctionRunner(FunctionEntry.from_file(path), run_id="run-id").run({})
    assert result.result == "attached"
    assert seen == [("run-id", "fake-key", "https://example.invalid")]


async def test_shared_extension_cannot_be_reused_by_another_declaration(tmp_path):
    from dataclasses import replace

    from mobilerun_functions.errors import FunctionsError

    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "from mobilerun.core.extensions import Extension\n"
        "@script(extensions=[Extension()])\nasync def run(ctx: Context): return 1\n"
    )
    entry = FunctionEntry.from_file(path)
    second = replace(entry, declaration=replace(entry.declaration))
    assert (await FunctionRunner(entry).run({})).ok
    with pytest.raises(FunctionsError, match="already used and closed"):
        await FunctionRunner(second).run({})


async def test_close_failure_does_not_mask_main_failure(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "from mobilerun.core.extensions import Extension\n"
        "class E(Extension):\n async def close(self): raise ValueError('secret')\n"
        "@script(extensions=[E()])\n"
        "async def run(ctx: Context): raise RuntimeError('secret')\n"
    )
    result = await FunctionRunner(FunctionEntry.from_file(path)).run({})
    assert result.error.message == "main raised RuntimeError"


@pytest.mark.parametrize(("length", "ok"), [(524286, True), (524287, False)])
async def test_result_size_serialized_boundary(tmp_path, length, ok):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n@script()\n"
        'def main(ctx: Context): return "a" * ' + str(length) + "\n"
    )
    result = await FunctionRunner(FunctionEntry.from_file(path)).run({})
    assert result.ok is ok
    if not ok:
        assert result.error.code == "result_too_large"


async def test_default_operator_per_run_and_native_extensions(tmp_path, monkeypatch):
    import importlib

    module = importlib.import_module("mobilerun_functions.function.runner")
    created = []

    class FakeOperator:
        def __init__(self, *, extensions, api_key, base_url):
            self.extensions = extensions
            created.append((self, api_key, base_url))

    monkeypatch.setattr(module, "CloudAgentOperator", FakeOperator, raising=False)
    monkeypatch.setenv("MOBILERUN_API_KEY", "fake-key")
    monkeypatch.setenv("MOBILERUN_BASE_URL", "https://fake.invalid/v1")
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef main(ctx: Context):\n"
        ' return int(ctx.operator is not None and not hasattr(ctx, "operators"))\n'
    )
    entry = FunctionEntry.from_file(path)
    assert (await FunctionRunner(entry).run({})).result == 1
    assert (await FunctionRunner(entry).run({})).result == 1
    assert len(created) == 2 and created[0][0] is not created[1][0]
    assert all(item[1:] == ("fake-key", "https://fake.invalid/v1") for item in created)


def test_script_rejects_removed_operator_argument():
    from mobilerun_functions import script

    with pytest.raises(TypeError, match="operators"):
        script(**{"operators": []})


def test_inspect_always_requires_tasks(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef main(ctx: Context): return 1\n"
    )
    assert FunctionEntry.from_file(path).inspect()["requires"]["tasks"] is True
