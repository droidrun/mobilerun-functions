from pathlib import Path

import pytest

from mobilerun_functions.errors import EntryError
from mobilerun_functions.function.entry import FunctionEntry

FIXTURES = Path(__file__).parents[1] / "fixtures"


def test_entry_schema_and_inspection():
    entry = FunctionEntry.from_file(FIXTURES / "device_main.py")
    assert entry.declaration.device and entry.is_async
    assert entry.input_model.model_json_schema()["required"] == ["goal"]
    assert set(entry.inspect()) == {
        "ok",
        "entrypoint",
        "async",
        "inputSchema",
        "outputSchema",
        "outputKind",
        "datasetKey",
        "sdkVersion",
        "warnings",
        "requires",
    }


def test_missing_main():
    with pytest.raises(EntryError):
        FunctionEntry.from_file(FIXTURES / "no_main.py")


def test_variadic_parameters_rejected(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, Device, script\n"
        "@script(device=Device())\ndef main(ctx: Context, *args): pass\n"
    )
    with pytest.raises(EntryError):
        FunctionEntry.from_file(path)


# Hosted worker schema validation and function-requirements contract.
KEYWORDS = set(
    (
        "type properties required items additionalProperties propertyNames anyOf oneOf allOf "
        "enum const default description format examples minimum maximum exclusiveMinimum "
        "exclusiveMaximum multipleOf minLength maxLength minItems maxItems uniqueItems "
        "minProperties maxProperties"
    ).split()
)
REQUIRES = {"device", "credentials", "mailbox", "proxy", "tasks", "ai"}


@pytest.mark.parametrize(
    "path,device",
    [
        (FIXTURES / "device_main.py", True),
        (Path(__file__).parents[2] / "examples/open_app.py", True),
    ],
)
def test_hosted_inspection_contract(path, device):
    info = FunctionEntry.from_file(path).inspect()
    assert info["requires"] == dict(
        device=device, credentials=[], mailbox=False, proxy=False, tasks=True, ai=False
    )
    assert set(info["requires"]) == REQUIRES

    def check(schema):
        if isinstance(schema, bool):
            return
        assert set(schema) <= KEYWORDS
        for key in ("items", "additionalProperties", "propertyNames"):
            if key in schema:
                check(schema[key])
        for child in schema.get("properties", {}).values():
            check(child)
        for key in ("anyOf", "oneOf", "allOf"):
            for child in schema.get(key, []):
                check(child)

    check(info["inputSchema"])
    check(info["outputSchema"])


@pytest.mark.parametrize(
    ("schema", "rule"),
    [
        ({"type": "object", "default": {"x": ["a"] * 2000}}, "nodes"),
        ({"type": "object", "default": [[0] for _ in range(33)]}, None),
        ({"type": "array", "uniqueItems": True, "items": {"type": "object"}}, "uniqueItems"),
        ({"type": "string", "format": "binary"}, "format"),
    ],
)
def test_hosted_rejects_unsupported_schemas(schema, rule, monkeypatch):
    if rule is None:
        value = 0
        for _ in range(33):
            value = [value]
        schema["default"] = value
        rule = "depth"
    entry = FunctionEntry.from_file(FIXTURES / "pure_main.py")
    monkeypatch.setattr(entry.input_model, "model_json_schema", lambda **kwargs: schema)
    with pytest.raises(EntryError, match=rule):
        entry.inspect()


def test_hosted_schema_accepts_scalar_unique_items():
    schema = {"type": "array", "uniqueItems": True, "items": {"type": "string"}}
    assert FunctionEntry._hosted_schema(schema) == schema


def test_decorated_entry_discovery_and_context(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, Device, script\n"
        "from pydantic import BaseModel\nclass Input(BaseModel):\n email: str\n"
        "@script()\ndef signup(ctx: Context, inp: Input): pass\n"
    )
    entry = FunctionEntry.from_file(path)
    assert entry.fn.__name__ == "signup"
    assert list(entry.input_model.model_fields) == ["email"]
    assert entry.declaration.device is None
    assert entry.inspect()["entrypoint"] == "signup"
    path.write_text(
        "from mobilerun_functions import Context, Device, script\n"
        "@script(device=Device())\ndef a(ctx: Context): pass\n"
        "@script(device=Device())\ndef b(ctx: Context): pass\n"
    )
    with pytest.raises(EntryError, match="set __mobilerun_entry__"):
        FunctionEntry.from_file(path)
    path.write_text(
        "from mobilerun_functions import Context, Device, script\n"
        "@script(device=Device())\ndef a(): pass\n"
    )
    with pytest.raises(EntryError, match="context"):
        FunctionEntry.from_file(path)


@pytest.mark.parametrize("proxy", ["CloudFixedProxy", "CloudRotatingProxy"])
def test_requirements_from_declaration(tmp_path, proxy):
    path = tmp_path / "entry.py"
    path.write_text(f"""from mobilerun_functions import Context, Device, script
from mobilerun.core.mailbox import CloudMailbox
from mobilerun.core.proxy import {proxy}
@script(device=Device(), extensions=[CloudMailbox(label="work"), {proxy}()])
def signup(ctx: Context): pass
""")
    assert FunctionEntry.from_file(path).inspect()["requires"] == {
        "device": True,
        "credentials": [],
        "mailbox": True,
        "mailboxLabel": "work",
        "proxy": True,
        "tasks": True,
        "ai": False,
    }


def test_entry_marker_selects_function_and_missing_marker_fails(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef first(ctx: Context): pass\n"
        "@script()\ndef second(ctx: Context): pass\n"
        '__mobilerun_entry__ = "second"\n'
    )
    assert FunctionEntry.from_file(path).inspect()["entrypoint"] == "second"
    path.write_text(path.read_text().replace('"second"', '"missing"'))
    with pytest.raises(EntryError):
        FunctionEntry.from_file(path)


def test_invalid_entry_marker_is_not_treated_as_missing(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef only(ctx: Context): pass\n__mobilerun_entry__ = None\n"
    )
    with pytest.raises(EntryError):
        FunctionEntry.from_file(path)


def test_load_functions_and_aliases(tmp_path):
    path = tmp_path / "functions.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef first(ctx: Context): pass\n"
        "@script()\ndef second(ctx: Context): pass\n"
        "alias = first\n"
    )
    functions = FunctionEntry.load_functions(path)
    assert [f.deployed_name for f in functions.scripts] == ["first", "second"]


def test_unsupported_tuple_keyword_rejected(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "from pydantic import BaseModel\nclass Input(BaseModel):\n x: tuple[int, str]\n"
        "@script()\ndef main(ctx: Context, inp: Input): pass\n"
    )
    with pytest.raises(EntryError, match="prefixItems"):
        FunctionEntry.from_file(path).inspect()


def test_mailbox_label_limit(tmp_path):
    path = tmp_path / "entry.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "from mobilerun.core.mailbox import CloudMailbox\n"
        "@script(extensions=[CloudMailbox(label='x' * 256)])\ndef main(ctx: Context): pass\n"
    )
    with pytest.raises(EntryError, match="mailboxLabel"):
        FunctionEntry.from_file(path).inspect()


def test_loader_executes_supplied_source_snapshot(tmp_path):
    path = tmp_path / "entry.py"
    snapshot = (
        b"from mobilerun_functions import Context, script\n"
        b"@script()\ndef first(ctx: Context): pass\n"
    )
    path.write_bytes(snapshot.replace(b"first", b"other"))
    loaded = FunctionEntry.load_functions(path, source=snapshot)
    assert [fn.name for fn in loaded.scripts] == ["first"]
    assert not (tmp_path / "__pycache__").exists()
