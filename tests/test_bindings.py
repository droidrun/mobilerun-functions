"""Bindings are a declaration contract shared by inspect and run."""

import json

import pytest

PRELUDE = '''
from pydantic import BaseModel
from mobilerun_core import Device
from mobilerun_functions import (
    ref, type_credential, wait_or_stop,
    Context, Credential, Credentials, AI, Devices, Mailbox, Mailboxes, Proxies, Proxy, Tasks,
    binding, script,
)

class Input(BaseModel):
    mailbox_id: str = "business-value"
    proxy_id: str = "business-value"
'''


def source(fields, body="pass", *, before=""):
    return (
        PRELUDE + before + "\nclass Ctx(Context):\n    " + fields.replace("\n", "\n    ")
        + "\n\n@script\nasync def main(input: Input, ctx: Ctx) -> None:\n    " + body + "\n"
    )


def test_inspect_bindings_requires_and_keeps_business_input(inspect_source):
    code, out, err = inspect_source(source(
        'phone: Device\ntasks: Tasks = binding()\n'
        'netflix: Credentials = binding(package="com.netflix.mediaclient")\n'
        'gmail: Credentials = binding(package="com.google.android.gm")\n'
        'email: Mailbox\nproxy: Proxy\n'
        'ai: AI'
    ))
    assert code == 0, err
    document = json.loads(out)
    assert document["requires"] == {
        "device": True,
        "credentials": ["com.google.android.gm", "com.netflix.mediaclient"],
        "mailbox": True,
        "proxy": False,
        "tasks": True,
        "ai": True,
        "slots": [
            {"name": "netflix", "kind": "credentials", "many": False,
             "package": "com.netflix.mediaclient"},
            {"name": "gmail", "kind": "credentials", "many": False,
             "package": "com.google.android.gm"},
            {"name": "email", "kind": "mailbox", "many": False},
        ],
    }
    assert set(document["inputSchema"]["properties"]) == {"mailbox_id", "proxy_id"}
    assert "format" not in document["inputSchema"]["properties"]["mailbox_id"]
    assert "format" not in document["inputSchema"]["properties"]["proxy_id"]


def test_optionless_binding_equals_bare_annotation(inspect_source):
    code, bare, err = inspect_source(source("phone: Device\nemail: Mailbox\nproxy: Proxy"))
    assert code == 0, err
    code, explicit, err = inspect_source(source(
        "phone: Device = binding()\nemail: Mailbox = binding()\nproxy: Proxy = binding()"
    ))
    assert code == 0, err
    assert json.loads(bare)["requires"] == json.loads(explicit)["requires"]


def test_inspect_warns_once_per_local_only_binding(inspect_source):
    code, out, err = inspect_source(source("route: Proxy\npool: list[Proxy]\nroutes: Proxies"))
    assert code == 0, err
    document = json.loads(out)
    assert document["ok"] is True
    assert document["requires"]["slots"] == []
    assert document["warnings"] == [
        {
            "code": "local_only_binding",
            "message": f"{name}: {kind} bindings work in local runs only; hosted runs refuse them",
        }
        for name, kind in [("route", "Proxy"), ("pool", "Proxy"), ("routes", "Proxies")]
    ]


def test_inspect_does_not_warn_for_mailbox_or_phone_number(inspect_source):
    code, out, err = inspect_source(source(
        "mail: Mailbox\nline: PhoneNumber",
        before="from mobilerun_functions import PhoneNumber",
    ))
    assert code == 0, err
    assert json.loads(out)["warnings"] == []


def test_inspect_reports_phone_number_slots(inspect_source):
    code, out, err = inspect_source(source(
        "route: Proxy\nline: PhoneNumber\npool: list[PhoneNumber]\n"
        "lines: PhoneNumbers\nroutes: Proxies",
        before="from mobilerun_functions import PhoneNumber, PhoneNumbers",
    ))
    assert code == 0, err
    assert json.loads(out)["requires"] == {
        "device": False, "credentials": [], "mailbox": False, "proxy": False,
        "tasks": False, "ai": False,
        "slots": [
            {"name": "line", "kind": "phone_number", "many": False},
            {"name": "pool", "kind": "phone_number", "many": True},
            {"name": "lines", "kind": "phone_numbers", "many": False},
        ],
    }


def test_devices_does_not_change_inspect_requirements(inspect_source):
    baseline_code, baseline, baseline_err = inspect_source(source("ai: AI"))
    assert baseline_code == 0, baseline_err
    code, out, err = inspect_source(source("ai: AI\ndevices: Devices = binding()"))
    assert code == 0, err
    assert out == baseline


def test_all_slot_shapes_share_a_package(inspect_source):
    fields = """
signup: Mailbox
pool: list[Mailbox]
inboxes: Mailboxes
sender: Credential = binding(package="com.x")
accounts: list[Credential] = binding(package="com.x")
store: Credentials = binding(package="com.x")
"""
    code, out, err = inspect_source(source(fields.strip()))
    assert code == 0, err
    assert json.loads(out)["requires"] == {
        "device": False, "credentials": ["com.x"], "mailbox": True,
        "proxy": False, "tasks": False, "ai": False,
        "slots": [
            {"name": "signup", "kind": "mailbox", "many": False},
            {"name": "pool", "kind": "mailbox", "many": True},
            {"name": "inboxes", "kind": "mailboxes", "many": False},
            {"name": "sender", "kind": "credential", "many": False, "package": "com.x"},
            {"name": "accounts", "kind": "credential", "many": True, "package": "com.x"},
            {"name": "store", "kind": "credentials", "many": False, "package": "com.x"},
        ],
    }


def test_label_default_keeps_the_hosted_slot_shape(inspect_source):
    code, out, err = inspect_source(source('email: Mailbox = binding(label="work")'))
    assert code == 0, err
    assert json.loads(out)["requires"]["slots"] == [
        {"name": "email", "kind": "mailbox", "many": False},
    ]


@pytest.mark.parametrize("signature", ["input: Input", "input: Input, ctx: Context"])
def test_legacy_and_no_context_require_nothing(inspect_source, signature):
    code, out, _ = inspect_source(
        PRELUDE + f"\n@script\ndef main({signature}) -> None:\n    pass\n"
    )
    assert code == 0
    assert json.loads(out)["requires"] == {
        "device": False, "credentials": [], "mailbox": False, "proxy": False, "tasks": False,
        "ai": False, "slots": [],
    }


@pytest.mark.parametrize("field", [
    "phone: dict", "phone: Concrete", "phone: Device = Concrete()",
    'phone: Device = "cloud"', 'phone: Device = {}', "phone: list[Device]",
])
def test_inspect_rejects_implementations_and_other_types(inspect_source, field):
    code, out, err = inspect_source(source(field, before="\nclass Concrete:\n    pass\n"))
    assert code == 3
    assert json.loads(out)["error"]["message"] == (
        "phone: the implementation belongs in the local configuration; "
        "declare the interface type with binding(...)"
    )
    assert len(err.splitlines()) == 1


@pytest.mark.parametrize("fields,message", [
    ("phone: Device\nsecond: Device", "at most one Device"),
    ("devices: Devices\nsecond: Devices", "at most one Devices"),
    ("devices: Devices = binding(package='pkg')", "Devices accepts only binding()"),
    ("phone: Device\na: Tasks\nb: Tasks", "at most one Tasks"),
    ("a: Mailbox\na: Mailbox", "duplicate slot"),
    ("a: Proxy\na: Proxy", "duplicate slot"),
    ("a: AI\nb: AI", "at most one AI"),
    ("ai: AI = binding(package='pkg')", "accepts only binding()"),
    ("email: Mailbox = binding(package='pkg')", "accepts only binding()"),
    ("pool: list[Mailboxes]", "declare the interface"),
    ("store: list[Credentials]", "declare the interface"),
    ("login: Credential", "requires binding"),
    ("pool: list[Credential]", "requires binding"),
    ("phone: Device\nproxy: Proxy = binding(package='pkg')",
     "proxy: Proxy accepts only binding()"),
    ("tasks: Tasks", "tasks: requires a Device binding"),
    ("vault: Credentials", 'Credentials requires binding(package="...")'),
    ('phone: Device = binding(package="pkg")', "accepts only binding()"),
    ('phone: Device\ntasks: Tasks = "cloud"', "tasks: the implementation belongs"),
    ("proxies: list[Proxies]", "declare the interface"),
    ("pool: Proxies = binding(package='pkg')", "accepts only binding()"),
])
def test_invalid_declarations_fail_at_inspect_and_run(inspect_source, run_script, fields, message):
    script = source(fields)
    code, out, err = inspect_source(script)
    assert code == 3
    assert json.loads(out)["error"]["code"] == "entry_point_invalid"
    assert message in err
    assert len(err.splitlines()) == 1
    result = run_script(script)
    assert result.code == 3 and result.envelope is None
    assert result.err == err


@pytest.mark.parametrize("field", [
    'email: Mailbox = binding(input="mailbox_id")',
    'phone: Device\nproxy: Proxy = binding(input="proxy_id")',
    'phone: Device = binding(input="x")',
])
def test_input_bound_declarations_are_refused_at_inspect_and_run(inspect_source, run_script, field):
    script = source(field, 'raise AssertionError("main was called")')
    code, out, err = inspect_source(script)
    assert code == 3
    assert "unexpected keyword argument 'input'" in json.loads(out)["error"]["message"]
    result = run_script(script)
    assert result.code == 1
    assert "unexpected keyword argument 'input'" in result.envelope["error"]["message"]
    assert "main was called" not in result.err


def test_business_fields_named_like_resources_stay_in_the_schema(inspect_source):
    code, out, err = inspect_source(source("email: Mailbox"))
    assert code == 0, err
    assert set(json.loads(out)["inputSchema"]["properties"]) == {"mailbox_id", "proxy_id"}


def test_subclass_inherits_declarations(inspect_source):
    script = source("pass", before="\nclass Parent(Context):\n    phone: Device\n")
    script = script.replace("class Ctx(Context)", "class Ctx(Parent)")
    code, out, _ = inspect_source(script)
    assert code == 0
    assert json.loads(out)["requires"]["device"] is True


def test_missing_device_fails_before_main(run_script):
    result = run_script(source("device: Device", 'raise AssertionError("main was called")'))
    assert result.code == 1
    assert result.envelope["error"] == {
        "code": "script_error",
        "message": "NotAvailableError: ctx.device is not available: this run has no device",
        "retryable": False,
    }
    assert "main was called" not in result.err


def test_local_tasks_fail_before_main(run_script):
    result = run_script(source("device: Device\ntasks: Tasks", 'print("MAIN")'))
    assert result.code == 1
    assert result.envelope["error"]["message"] == "NotAvailableError: ctx.tasks needs --cloud"
    assert result.out == ""


def test_sync_empty_context_can_run_its_own_event_loop(run_script):
    script = source(
        "pass", 'print(asyncio.run(asyncio.sleep(0, result="ok")))',
        before="\nimport asyncio\n",
    ).replace("async def main", "def main")
    result = run_script(script)
    assert result.code == 0, result.err
    assert result.out == "ok\n"


@pytest.mark.parametrize("name", [
    "run", "log", "state", "dataset", "partial", "partial_reason", "files",
    "_private", "_device", "__dict__",
])
def test_reserved_context_binding_names_are_rejected(inspect_source, run_script, name):
    script = source(f"{name}: Device")
    code, out, err = inspect_source(script)
    assert code == 3
    assert json.loads(out)["error"]["message"] == (
        f"{name}: reserved Context member; choose another name"
    )
    assert len(err.splitlines()) == 1
    result = run_script(script)
    assert result.code == 3 and result.envelope is None
    assert result.err == err


def test_postponed_annotations_declare_the_same_device(inspect_source):
    script = "from __future__ import annotations\n" + source("any_name: Device")
    code, out, err = inspect_source(script)
    assert code == 0, err
    assert json.loads(out)["requires"] == {
        "device": True, "credentials": [], "mailbox": False, "proxy": False, "tasks": False,
        "ai": False, "slots": [],
    }


def test_a_subclass_of_the_core_device_is_not_a_device_binding(inspect_source):
    script = source("phone: Sub", before="\nclass Sub(Device):\n    pass\n")
    code, out, _ = inspect_source(script)
    assert code == 3
    assert json.loads(out)["error"]["message"].startswith("phone: the implementation belongs")


@pytest.mark.parametrize("fields", [
    "phone: Device",
    "phone: Device\ntasks: Tasks",
    "phone: Device\nproxy: Proxy",
    "devices: Devices",
])
def test_a_sync_entry_point_cannot_declare_the_device(inspect_source, run_script, fields):
    script = source(fields).replace("async def main", "def main")
    code, out, err = inspect_source(script)
    assert code == 3
    assert json.loads(out)["error"]["code"] == "entry_point_invalid"
    assert "a Device or Devices binding needs an async entry point" in err
    assert len(err.splitlines()) == 1
    result = run_script(script)
    assert result.code == 3 and result.envelope is None


@pytest.mark.parametrize("annotation", [
    "mobilerun_core.BlockingDevice", "CloudDevice", "Device | None",
])
def test_another_core_type_is_not_a_device_binding(inspect_source, run_script, annotation):
    script = source(
        f"phone: {annotation}",
        before="\nimport mobilerun_core\nfrom mobilerun_core import CloudDevice\n",
    )
    code, out, err = inspect_source(script)
    assert code == 3
    document = json.loads(out)["error"]
    assert document["code"] == "entry_point_invalid"
    assert document["message"] == "phone: declare the device as mobilerun_core.Device"
    assert len(err.splitlines()) == 1
    result = run_script(script)
    assert result.code == 3 and result.envelope is None


def test_core_domain_interfaces_are_slot_annotations_but_concrete_implementations_are_not(
    inspect_source,
):
    """Interfaces (Mailbox, Tasks, ...) declare slots; a concrete core class such as
    CloudMailbox is rejected as a slot annotation with the implementation hint."""
    code, out, err = inspect_source(source(
        'phone: Device\ntasks: Tasks\nemail: Mailbox\ninboxes: Mailboxes\n'
        'login: Credential = binding(package="app")',
        before="\nfrom mobilerun_core.domains import Device, Credential, Mailbox, Tasks\n",
    ))
    assert code == 0, err
    document = json.loads(out)
    assert document["requires"]["device"] is True
    assert [slot["kind"] for slot in document["requires"]["slots"]] == [
        "mailbox", "mailboxes", "credential",
    ]
    code, out, _ = inspect_source(source(
        "inbox: AsyncMailbox", before="\nfrom mobilerun_sdk.sdk import AsyncMailbox\n"
    ))
    assert code == 3
    assert json.loads(out)["error"]["message"].startswith("inbox: the implementation belongs")


@pytest.mark.parametrize("field,line", [
    ("signup: Mailbox", "signup: MAILBOX_ID"),
    ('accounts: list[Credential] = binding(package="app")', "accounts: [CREDENTIAL_ID]"),
])
def test_unbound_slots_name_the_missing_line(run_script, field, line):
    result = run_script(source(field, 'print("MAIN")'))
    assert result.code == 1
    assert line in result.envelope["error"]["message"]
    assert "--bindings-file" in result.err
    assert result.out == ""


@pytest.mark.parametrize("mapping", [
    {"extra": "unknown"},
    {"account": {"file": "x", "account": "work", "password": "inline-canary"}},
    {"account": ["work"]},
    {"pool": "work"},
    {"store": "work"},
    {"email": {"file": "x"}},
])
def test_invalid_bindings_are_usage_errors(run_script, mapping):
    fields = (
        'account: Credential = binding(package="app")\n'
        'store: Credentials = binding(package="app")\n'
        'pool: list[Mailbox]\nemail: Mailbox'
    )
    result = run_script(source(fields, 'print("MAIN")'), bindings=mapping)
    assert result.code == 64
    assert result.envelope is None
    assert "inline-canary" not in result.err
    assert result.out == ""


def test_cloud_refuses_a_local_file_binding(tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text("app: {work: {user: example}}")
    path.chmod(0o600)
    result = run_script(
        source('sender: Credential = binding(package="app")', 'print("MAIN")'),
        bindings={"sender": {"file": str(path), "account": "work"}},
        extra_args=["--cloud"],
    )
    assert result.code == 64
    assert result.err == "invalid binding for sender; use references only\n"
    assert result.envelope is None
    assert result.out == ""


def test_local_yaml_slots_keep_order_and_allow_empty_lists(tmp_path, run_script):
    path = tmp_path / "entries.yaml"
    path.write_text("app: {one: {user: a}, two: {user: b}}")
    path.chmod(0o600)
    config = tmp_path / "slots.yaml"
    config.write_text(
        f"sender: {{file: {path}, account: app/one}}\n"
        f"accounts: {{file: {path}, accounts: [app/two, app/one]}}\n"
        f"store: {{file: {path}}}\npool: []\n"
    )
    script = source(
        'sender: Credential = binding(package="app")\n'
        'accounts: list[Credential] = binding(package="app")\n'
        'store: Credentials = binding(package="app")\npool: list[Mailbox]',
        'print(ctx.sender.package_name, ctx.sender.info.credential_name, '
        '[a.info.credential_name for a in ctx.accounts], ctx.pool)'
        '\n    print(tuple(f.field_type for f in (await ctx.store.get("app/two")).info.fields))',
    )
    result = run_script(script, extra_args=["--bindings-file", str(config)])
    assert result.code == 0, result.err
    assert result.out == "app one ['two', 'one'] []\n('user',)\n"


@pytest.mark.parametrize("annotation,many", [("Mailbox", False), ("list[Mailbox]", True)])
def test_subclass_can_override_a_mailbox_slot(inspect_source, annotation, many):
    parent = "\nclass Parent(Context):\n    signup: Mailbox\n"
    script = source(f"signup: {annotation}", before=parent)
    code, out, err = inspect_source(script.replace("class Ctx(Context)", "class Ctx(Parent)"))
    assert code == 0, err
    assert json.loads(out)["requires"]["slots"] == [
        {"name": "signup", "kind": "mailbox", "many": many}
    ]


def test_relative_credentials_file_is_next_to_bindings(tmp_path, monkeypatch, run_script):
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "conf"
    config.mkdir()
    credentials = config / "credentials.yaml"
    credentials.write_text("app: {work: {user: example}}")
    credentials.chmod(0o600)
    (config / "bindings.yaml").write_text("sender: {file: credentials.yaml, account: app/work}")
    result = run_script(
        source(
            'sender: Credential = binding(package="app")', "print(ctx.sender.info.credential_name)"
        ),
        extra_args=["--bindings-file", "conf/bindings.yaml"],
    )
    assert result.code == 0, result.err
    assert result.out == "work\n"


@pytest.mark.parametrize("field", [
    'email: Mailbox = binding(label=" ")',
    'email: Mailbox = binding(label=42)',
    'email: Mailbox = binding(label=None)',
    'email: Mailbox = binding(label="work", package="app")',
    'pool: list[Mailbox] = binding(label="work")',
    'boxes: Mailboxes = binding(label="work")',
    'login: Credential = binding(package="app", label="work")',
])
def test_invalid_label_declaration(inspect_source, field):
    code, out, _ = inspect_source(source(field))
    assert code == 3
    assert "single Mailbox" in json.loads(out)["error"]["message"]


ID = "94805d07-f463-4a2d-b84d-bc4563049fe4"
SECOND_ID = "7a6b5c4d-3e2f-4a10-9b8c-7d6e5f4a3b2c"


@pytest.fixture
def read(tmp_path, write_script):
    from mobilerun_functions._internal.run.bindings_file import read_bindings
    from mobilerun_functions._internal.script.loader import load_script

    def _read(mapping, *, cloud=True):
        entry = load_script(write_script(source(
            'one: Credential = binding(package="app")\n'
            'many: list[Credential] = binding(package="app")\n'
            'store: Credentials = binding(package="app")\npool: list[Mailbox]\nemail: Mailbox'
        )))
        path = tmp_path / "bindings.json"
        path.write_text(json.dumps(mapping))
        return read_bindings(entry, str(path), cloud=cloud)

    return _read


def test_a_plain_string_is_an_id(read):
    from mobilerun_functions._internal.run.bindings_file import Selection

    assert read({"one": ID, "many": [ID, SECOND_ID], "email": ID}) == {
        "one": Selection([ID]),
        "many": Selection([ID, SECOND_ID]),
        "email": Selection([ID]),
    }


def test_a_local_file_binding_names_the_credential_by_its_package_name_id(read, tmp_path):
    from mobilerun_functions._internal.run.bindings_file import Selection

    file = tmp_path / "credentials.yaml"
    assert read({"one": {"file": str(file), "account": "app/work"}}, cloud=False) == {
        "one": Selection(["app/work"], file),
    }


@pytest.mark.parametrize("mapping", [
    {"one": {"id": ""}},
    {"one": {"id": "  "}},
    {"one": {"id": 7}},
    {"one": {"id": ID, "name": "work"}},
    {"one": [{"id": ID}]},
    {"many": {"id": ID}},
    {"many": [{"id": ID, "name": "work"}]},
    {"many": [["work"]]},
    {"email": {"id": ID}},
    {"pool": [{"id": ID}]},
    {"store": {"id": ID}},
])
def test_other_id_shapes_are_usage_errors(read, mapping):
    from mobilerun_functions import RunnerFault

    with pytest.raises(RunnerFault, match="use references only"):
        read(mapping)


@pytest.mark.parametrize("mapping", [
    {"one": {"name": " "}},
    {"one": {"name": 1}},
    {"one": {"name": "work", "file": "x", "account": "app/work"}},
    {"one": {"label": "work"}},
    {"email": {"name": "work"}},
    {"email": {"label": "work", "extra": True}},
    {"email": {"label": None}},
    {"email": {"label": " "}},
    {"email": {"label": ["work"]}},
    {"email": {"label": 1}},
    {"store": {"name": "work"}},
    {"many": {"name": "work"}},
    {"pool": {"label": "work"}},
    {"pool": [{"label": "work"}]},
])
def test_invalid_named_selection(read, mapping):
    from mobilerun_functions import RunnerFault

    with pytest.raises(RunnerFault, match="use references only"):
        read(mapping, cloud=False)
