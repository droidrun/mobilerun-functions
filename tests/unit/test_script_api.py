"""The script API accepts one validated input model."""

import pytest
from pydantic import BaseModel


async def test_alias_wire_payload_schema_and_runner_roundtrip(monkeypatch):
    from types import SimpleNamespace

    from pydantic import Field

    from mobilerun_functions import Context, script
    from mobilerun_functions.function import script as script_module
    from mobilerun_functions.function.entry import FunctionEntry
    from mobilerun_functions.function.runner import FunctionRunner

    class Input(BaseModel):
        customer_id: int = Field(alias="customerId")

    sent = []

    class Runner:
        async def find_function(self, name):
            return SimpleNamespace(
                id="id",
                latest_ready_version=1,
                latest_version=SimpleNamespace(version=1, requires=None),
            )

        async def run(self, function_id, inputs, device_id, version):
            sent.append(inputs)
            return SimpleNamespace(status="done", outcome="succeeded", result="ok")

        async def aclose(self):
            pass

    monkeypatch.setattr(script_module, "FunctionCloudRunner", Runner)

    @script()
    def example(ctx: Context, inp: Input) -> int:
        return inp.customer_id

    entry = FunctionEntry.from_function(example)
    assert entry.inspect()["inputSchema"]["required"] == ["customerId"]
    assert await example.start(Input(customerId=42)) == "ok"
    assert await example.start(customerId=42) == "ok"
    assert sent == [{"customerId": 42}, {"customerId": 42}]
    result = await FunctionRunner(entry).run(sent[0])
    assert result.ok and result.result == 42


@pytest.mark.parametrize(
    "model",
    [BaseModel, pytest.param("root", id="root-model"), pytest.param("empty", id="empty-model")],
)
def test_invalid_input_model_shape_is_rejected(model):
    from pydantic import RootModel

    from mobilerun_functions import Context, script
    from mobilerun_functions.errors import EntryError
    from mobilerun_functions.function.entry import FunctionEntry

    class Empty(BaseModel):
        pass

    if model == "root":
        model = RootModel[list[str]]
    elif model == "empty":
        model = Empty

    def fn(ctx: Context, inp):
        pass

    fn.__annotations__["inp"] = model
    with pytest.raises(EntryError, match="input must be a pydantic model with fields "):
        FunctionEntry.from_function(script()(fn))


def test_non_object_custom_input_schema_is_rejected():
    from mobilerun_functions import Context, script
    from mobilerun_functions.errors import EntryError
    from mobilerun_functions.function.entry import FunctionEntry

    class Input(BaseModel):
        value: str

        @classmethod
        def model_json_schema(cls, **kwargs):
            return {"type": "string"}

    @script()
    def example(ctx: Context, inp: Input):
        pass

    with pytest.raises(EntryError, match="input must be a pydantic model with fields"):
        FunctionEntry.from_function(example)


@pytest.mark.parametrize("alias_kind", ["different", "choices", "path"])
@pytest.mark.parametrize("nested", [False, True])
def test_rejects_mismatched_and_complex_validation_aliases(alias_kind, nested):

    from pydantic import AliasChoices, AliasPath, Field, create_model

    from mobilerun_functions import Context, script
    from mobilerun_functions.errors import EntryError
    from mobilerun_functions.function.entry import FunctionEntry

    alias = {
        "different": "readKey",
        "choices": AliasChoices("readKey", "other"),
        "path": AliasPath("data", "readKey"),
    }[alias_kind]
    Inner = create_model(
        "Inner", customer_id=(str, Field(validation_alias=alias, serialization_alias="writeKey"))
    )
    Model = create_model("Outer", children=(list[Inner | None], ...)) if nested else Inner

    def example(ctx: Context, inp):
        pass

    example.__annotations__["inp"] = Model
    with pytest.raises(EntryError, match="field customer_id: use Field\\(alias=\\.\\.\\.\\) only"):
        FunctionEntry.from_function(script()(example))


def test_matching_alias_is_accepted_in_nested_model():
    from pydantic import Field

    from mobilerun_functions import Context, script
    from mobilerun_functions.function.entry import FunctionEntry

    class Inner(BaseModel):
        customer_id: str = Field(alias="customerId")

    class Input(BaseModel):
        children: list[Inner]

    @script()
    def example(ctx: Context, inp: Input):
        pass

    assert FunctionEntry.from_function(example).input_model is Input


def test_serialization_only_alias_is_rejected():
    from pydantic import Field

    from mobilerun_functions import Context, script
    from mobilerun_functions.errors import EntryError
    from mobilerun_functions.function.entry import FunctionEntry

    class Input(BaseModel):
        value: str = Field(serialization_alias="wireValue")

    @script()
    def example(ctx: Context, inp: Input):
        pass

    with pytest.raises(EntryError, match="field value: use Field"):
        FunctionEntry.from_function(example)


async def test_start_validation_traceback_does_not_expose_input():
    import traceback

    from mobilerun_functions import Context, script
    from mobilerun_functions.errors import InputError

    class Input(BaseModel):
        count: int

    @script()
    def example(ctx: Context, inp: Input):
        pass

    secret = "SENTINEL_PRIVATE_VALUE"
    try:
        await example.start(count=secret)
    except InputError as exc:
        assert "SENTINEL_PRIVATE_VALUE" not in "".join(traceback.format_exception(exc))
        assert exc.__suppress_context__
    else:
        pytest.fail("invalid input accepted")


def test_script_input_schema_and_execution():
    from mobilerun_functions import Context, script
    from mobilerun_functions.function.entry import FunctionEntry

    class Input(BaseModel):
        product: str
        max_price: float = 450.0

    @script()
    def price_check(ctx: Context, inp: Input) -> bool:
        return bool(inp.product)

    entry = FunctionEntry.from_function(price_check)
    assert entry.input_model is Input
    assert entry.inspect()["inputSchema"]["required"] == ["product"]


def test_model_output_schema_and_old_names_are_not_exports():
    import mobilerun_functions
    from mobilerun_functions import Context, script
    from mobilerun_functions.function.entry import FunctionEntry

    class Output(BaseModel):
        found: bool

    @script()
    def example(ctx: Context) -> Output:
        return Output(found=True)

    assert FunctionEntry.from_function(example).inspect()["outputSchema"]["properties"] == {
        "found": {"type": "boolean"}
    }
    assert not hasattr(mobilerun_functions, "FunctionContext")
    assert not hasattr(mobilerun_functions, "Function")
    assert "function" not in mobilerun_functions.__all__


async def test_runner_supplies_validated_model():
    from mobilerun_functions import Context, script
    from mobilerun_functions.function.entry import FunctionEntry
    from mobilerun_functions.function.runner import FunctionRunner

    class Input(BaseModel):
        count: int

    @script()
    def example(ctx: Context, inp: Input) -> int:
        return inp.count + 1

    result = await FunctionRunner(FunctionEntry.from_function(example)).run({"count": "2"})
    assert result.ok and result.result == 3


async def test_runner_executes_context_only_script():
    from mobilerun_functions import Context, script
    from mobilerun_functions.function.entry import FunctionEntry
    from mobilerun_functions.function.runner import FunctionRunner

    @script()
    def example(ctx: Context) -> int:
        return 42

    result = await FunctionRunner(FunctionEntry.from_function(example)).run({})
    assert result.ok and result.result == 42


async def test_start_accepts_model_or_fields_but_not_both(monkeypatch):
    from types import SimpleNamespace

    from mobilerun_functions import Context, script
    from mobilerun_functions.function import script as script_module

    class Input(BaseModel):
        count: int = 2

    sent = []

    class Runner:
        async def find_function(self, name):
            return SimpleNamespace(
                id="id",
                latest_ready_version=1,
                latest_version=SimpleNamespace(version=1, requires=None),
            )

        async def run(self, function_id, inputs, device_id, version):
            sent.append(inputs)
            return SimpleNamespace(status="done", outcome="succeeded", result="ok")

        async def aclose(self):
            pass

    monkeypatch.setattr(script_module, "FunctionCloudRunner", Runner)

    @script()
    def example(ctx: Context, inp: Input):
        return inp.count

    assert await example.start(Input(count=4)) == "ok"
    assert await example.start(count="3") == "ok"
    assert sent == [{"count": 4}, {"count": 3}]
    with pytest.raises(ValueError, match="either"):
        await example.start(Input(), count=3)
    from mobilerun_functions.errors import InputError

    with pytest.raises(InputError, match="Input validation failed"):
        await example.start(count="secret-not-a-number")


@pytest.mark.parametrize(
    "signature",
    [
        "ctx: Context, x: str",
        "ctx: Context, inp: Input, extra: int",
        "ctx: Context, *args",
        "ctx: Context, **kwargs",
        "ctx: int",
        "ctx: Context, *, inp: Input",
        "ctx",
        "ctx: Context, inp: Input = None",
        "ctx: Context = None",
    ],
)
def test_invalid_signatures_raise_entry_error(signature, tmp_path):
    from mobilerun_functions.errors import EntryError
    from mobilerun_functions.function.entry import FunctionEntry

    path = tmp_path / "entry.py"
    path.write_text(
        "from pydantic import BaseModel\nfrom mobilerun_functions import script, Context\n"
        "class Input(BaseModel):\n    product: str\n"
        f"@script()\ndef example({signature}): pass\n"
    )
    with pytest.raises(EntryError):
        FunctionEntry.from_file(path)
