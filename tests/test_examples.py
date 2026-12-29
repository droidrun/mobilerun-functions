"""Runnable examples keep their public contracts and stay offline under test."""

import json
import re
import shutil
import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import pytest
import yaml
from mobilerun_sdk.sdk import AsyncNumberMessage, AsyncPhoneNumber
from mobilerun_sdk.types.number_retrieve_response import NumberRetrieveResponse
from mobilerun_sdk.types.numbers.message_list_response import Item as MessageItem
from test_sdk_bindings import NUMBER_ROW

from mobilerun_functions import Device, Devices
from mobilerun_functions._internal import cli
from mobilerun_functions._internal.run.bindings_file import (
    Selection,
    read_bindings,
)
from mobilerun_functions._internal.script.loader import load_script
from mobilerun_functions.testing import (
    FakeAI,
    FakeCredential,
    FakeCredentials,
    FakeMailbox,
    run_script,
)

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
EXPECTED_REQUIRES = {
    "hello": {
        "device": False,
        "credentials": [],
        "mailbox": False,
        "slots": [],
        "proxy": False,
        "tasks": False,
        "ai": False,
    },
    "create_device": {
        "device": False,
        "credentials": [],
        "mailbox": False,
        "slots": [],
        "proxy": False,
        "tasks": False,
        "ai": False,
    },
    "device_read_screen": {
        "device": True,
        "credentials": [],
        "mailbox": False,
        "slots": [],
        "proxy": False,
        "tasks": False,
        "ai": False,
    },
    "ai_classify": {
        "device": False,
        "credentials": [],
        "mailbox": False,
        "slots": [],
        "proxy": False,
        "tasks": False,
        "ai": True,
    },
    "tasks_step": {
        "device": True,
        "credentials": [],
        "mailbox": False,
        "slots": [],
        "proxy": False,
        "tasks": True,
        "ai": False,
    },
    "login_credential": {
        "device": True,
        "credentials": ["com.example.app"],
        "mailbox": False,
        "slots": [
            {"name": "login", "kind": "credential", "package": "com.example.app", "many": False}
        ],
        "proxy": False,
        "tasks": False,
        "ai": False,
    },
    "signup_mailbox": {
        "device": False,
        "credentials": [],
        "mailbox": True,
        "slots": [{"name": "signup", "kind": "mailbox", "many": False}],
        "proxy": False,
        "tasks": False,
        "ai": False,
    },
    "phone_number": {
        "device": False,
        "credentials": [],
        "mailbox": False,
        "slots": [{"name": "line", "kind": "phone_number", "many": False}],
        "proxy": False,
        "tasks": False,
        "ai": False,
    },
    "many_accounts": {
        "device": False,
        "credentials": ["com.example.app"],
        "mailbox": True,
        "slots": [
            {"name": "accounts", "kind": "credential", "package": "com.example.app", "many": True},
            {"name": "pool", "kind": "mailbox", "many": True},
        ],
        "proxy": False,
        "tasks": False,
        "ai": False,
    },
    "list_collections": {
        "device": False,
        "credentials": ["com.example.app"],
        "mailbox": True,
        "slots": [
            {"name": "store", "kind": "credentials", "package": "com.example.app", "many": False},
            {"name": "inboxes", "kind": "mailboxes", "many": False},
        ],
        "proxy": False,
        "tasks": False,
        "ai": False,
    },
    "bindings": {
        "device": True,
        "credentials": ["com.example.app"],
        "mailbox": True,
        "slots": [
            {
                "name": "credentials",
                "kind": "credential",
                "package": "com.example.app",
                "many": False,
            },
            {"name": "mailbox", "kind": "mailbox", "many": False},
        ],
        "proxy": False,
        "tasks": True,
        "ai": True,
    },
}


_INSPECTED = {}


@pytest.fixture
def inspected_examples(capsys):
    if not _INSPECTED:
        for path in sorted(EXAMPLES.glob("*.py")):
            assert cli.main(["inspect", str(path)]) == 0
            _INSPECTED[path.stem] = json.loads(capsys.readouterr().out)
    return _INSPECTED


@pytest.mark.parametrize("name", EXPECTED_REQUIRES)
def test_every_example_inspects_with_its_literal_contract(name, inspected_examples):
    doc = inspected_examples[name]
    assert doc["requires"] == EXPECTED_REQUIRES[name]
    assert doc["warnings"] == []


def test_example_registry_is_complete():
    assert {p.stem for p in EXAMPLES.glob("*.py")} == set(EXPECTED_REQUIRES)


def test_readme_links_every_example_and_bindings_file():
    readme = (ROOT / "README.md").read_text()
    links = re.findall(r"\]\((examples/[^)]+)\)", readme)
    assert links
    for link in links:
        assert (ROOT / link).is_file(), link
    for path in EXAMPLES.glob("*.py"):
        assert f"examples/{path.name}" in links
    for path in (EXAMPLES / "bindings").glob("*.yaml"):
        assert f"examples/bindings/{path.name}" in links


@pytest.fixture
def offline(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("examples must not connect to a network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    for name in ("MOBILERUN_API_KEY", "MOBILERUN_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


class FakeMailboxes:
    """The public Mailboxes protocol has no bundled collection fake."""

    async def list(self):
        from mobilerun_sdk.sdk import AsyncMailbox
        from mobilerun_sdk.types.mailbox_list_response import Item
        from test_sdk_bindings import mailbox_item

        yield AsyncMailbox(
            None,
            "mailbox-demo",
            Item.model_validate(mailbox_item("mailbox-demo", "signup", "signup@example.test")),
        )

    async def get(self, id):
        assert id == "mailbox-demo"
        return FakeMailbox("signup@example.test")


@pytest.mark.usefixtures("offline")
@pytest.mark.parametrize(
    "name, input, ports, expected",
    [
        ("hello", {}, {}, {"message": "Hello, world!"}),
        (
            "signup_mailbox",
            {},
            {"signup": FakeMailbox("signup@example.test")},
            {"address": "signup@example.test", "code_arrived": False},
        ),
        (
            "many_accounts",
            {},
            {
                "accounts": [
                    FakeCredential("com.example.app", "work", ["username", "password"]),
                    FakeCredential("com.example.app", "shop", ["username"]),
                ],
                "pool": [FakeMailbox("signup@example.test"), FakeMailbox("shop@example.test")],
            },
            {
                "accounts": ["work", "shop"],
                "addresses": ["signup@example.test", "shop@example.test"],
            },
        ),
        (
            "list_collections",
            {},
            {
                "store": FakeCredentials(
                    [FakeCredential("com.example.app", "work", ["username", "password"])]
                ),
                "inboxes": FakeMailboxes(),
            },
            {
                "accounts": {"work": ["username", "password"]},
                "mailbox_ids": ["mailbox-demo"],
                "selected_account": "work",
                "selected_mailbox": "mailbox-demo",
            },
        ),
        (
            "list_collections",
            {"account_prefix": "shop", "mailbox_label": "absent"},
            {
                "store": FakeCredentials(
                    [
                        FakeCredential("com.example.app", "work", ["username", "password"]),
                        FakeCredential("com.example.app", "shop", ["username", "password"]),
                    ]
                ),
                "inboxes": FakeMailboxes(),
            },
            {
                "accounts": {"work": ["username", "password"], "shop": ["username", "password"]},
                "mailbox_ids": ["mailbox-demo"],
                "selected_account": "shop",
                "selected_mailbox": None,
            },
        ),
    ],
)
def test_non_device_examples_run_with_public_fakes(name, input, ports, expected):
    envelope = run_script(EXAMPLES / f"{name}.py", input, **ports)
    assert envelope["ok"] is True, envelope
    assert envelope["result"] == expected


@pytest.mark.usefixtures("offline")
@pytest.mark.parametrize(
    "start_app_error, succeeded",
    [
        pytest.param(None, True, id="success"),
        pytest.param(RuntimeError("app failed to start"), False, id="start-app-error"),
    ],
)
def test_create_device_example_terminates_created_phone(start_app_error, succeeded):
    phone = AsyncMock(spec=Device)
    phone.id = "created-phone"
    phone.start_app.side_effect = start_app_error
    phone.observe.return_value = SimpleNamespace(elements=())
    devices = AsyncMock(spec=Devices)
    devices.create.return_value = phone

    with patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
        phone.attach_mock(sleep, "settle")
        envelope = run_script(EXAMPLES / "create_device.py", devices=devices)

    devices.terminate.assert_awaited_once_with("created-phone")
    assert envelope["ok"] is succeeded, envelope
    if succeeded:
        sleep.assert_awaited_once_with(3)
        assert phone.mock_calls == [
            call.start_app("com.android.settings"),
            call.settle(3),
            call.observe(screenshot=False),
        ]
    else:
        sleep.assert_not_awaited()


@pytest.mark.usefixtures("offline")
def test_phone_number_counts_inbound_messages_without_exposing_them(capsys, caplog):
    info = NumberRetrieveResponse.model_validate({"data": NUMBER_ROW})
    number = AsyncPhoneNumber(None, "n1", info)
    message = MessageItem.model_validate({
        "id": "m1", "direction": "inbound", "kind": "message", "body": "private text",
        "status": "received", "createdAt": "2026-01-02T00:00:00Z",
        "occurredAt": "2026-01-02T00:00:00Z",
    })

    async def messages():
        yield AsyncNumberMessage(None, message.id, message, info_root="")

    before = datetime.now(UTC)
    with patch.object(number.messages, "list", return_value=messages()) as list_messages:
        envelope = run_script(EXAMPLES / "phone_number.py", line=number)
    after = datetime.now(UTC)

    assert envelope["ok"] is True, envelope
    assert envelope["result"] == {"state": "active", "inbound_count": 1}
    list_messages.assert_called_once()
    since = list_messages.call_args.kwargs["since"]
    assert list_messages.call_args == call(direction="inbound", since=since)
    assert before - timedelta(minutes=10) <= since <= after - timedelta(minutes=10)
    captured = capsys.readouterr()
    output = json.dumps(envelope) + captured.out + captured.err + caplog.text
    assert message.body not in output
    assert number.phone_number not in output


@pytest.mark.usefixtures("offline")
def test_signup_reports_arrival_without_exposing_the_code(capsys, caplog):
    mailbox = FakeMailbox("signup@example.test", codes=["482915"])
    envelope = run_script(
        EXAMPLES / "signup_mailbox.py",
        {"sender": "no-reply@example.test"},
        signup=mailbox,
    )
    assert mailbox.waits == [
        {
            "sender": "no-reply@example.test",
            "timeout": 60,
            "after": __import__("mobilerun_sdk").omit,
        }
    ]
    assert envelope["ok"] is True, envelope
    assert envelope["result"] == {"address": "signup@example.test", "code_arrived": True}
    assert "482915" not in json.dumps(envelope)
    captured = capsys.readouterr()
    assert "482915" not in captured.out + captured.err + caplog.text


@pytest.mark.usefixtures("offline")
@pytest.mark.parametrize(
    "reply, label",
    [
        ("Support.", "support"),
        ("SUPPORT", "support"),
        ("sales", "sales"),
        ("unknown label", "other"),
        (None, "other"),
    ],
)
def test_ai_classification_normalises_noncanonical_replies(reply, label):
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
    )
    with patch.object(FakeAI, "openai", return_value=client):
        envelope = run_script(
            EXAMPLES / "ai_classify.py",
            {"text": "Please cancel my subscription"},
            ai=FakeAI(),
        )
    assert envelope["ok"] is True, envelope
    assert envelope["result"] == {"label": label}
    client.chat.completions.create.assert_awaited_once_with(
        model="openai/gpt-4o",
        messages=[
            {"role": "system", "content": "Reply with one label only: sales, support, or other."},
            {"role": "user", "content": "Please cancel my subscription"},
        ],
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="git is unavailable")
def test_private_credentials_copy_is_ignored():
    result = subprocess.run(
        ["git", "check-ignore", "-q", "examples/credentials.yaml"],
        cwd=ROOT,
    )
    assert result.returncode == 0


@pytest.mark.parametrize(
    "name, expected",
    [
        (
            "bindings",
            {
                "credentials": Selection(["00000000-0000-0000-0000-000000000002"]),
                "mailbox": Selection(["00000000-0000-0000-0000-000000000001"]),
            },
        ),
        (
            "login_credential",
            {
                "login": Selection(
                    ["com.example.app/work"], EXAMPLES / "bindings" / "../credentials.yaml"
                )
            },
        ),
        (
            "signup_mailbox",
            {"signup": Selection(["00000000-0000-0000-0000-000000000001"])},
        ),
        (
            "phone_number",
            {"line": Selection(["00000000-0000-0000-0000-000000000001"])},
        ),
        (
            "many_accounts",
            {
                "accounts": Selection(
                    ["com.example.app/work", "com.example.app/shop"],
                    EXAMPLES / "bindings" / "../credentials.yaml",
                ),
                "pool": Selection(["00000000-0000-0000-0000-000000000001"]),
            },
        ),
        (
            "list_collections",
            {"store": Selection([], EXAMPLES / "bindings" / "../credentials.yaml")},
        ),
    ],
)
def test_bindings_samples_use_the_real_loader(name, expected, inspected_examples):
    entry = load_script(EXAMPLES / f"{name}.py")
    actual = read_bindings(entry, str(EXAMPLES / "bindings" / f"{name}.yaml"), cloud=False)
    assert actual == expected
    assert actual.keys() <= {slot["name"] for slot in inspected_examples[name]["requires"]["slots"]}


def test_credentials_sample_has_the_referenced_accounts_and_fields():
    sample = yaml.safe_load((EXAMPLES / "credentials.example.yaml").read_text())
    assert {
        package: {name: list(fields) for name, fields in accounts.items()}
        for package, accounts in sample.items()
    } == {
        "com.example.app": {"work": ["username", "password"], "shop": ["username", "password"]},
    }
