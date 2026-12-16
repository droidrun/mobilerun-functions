"""Runnable examples keep their public contracts and stay offline under test."""

import json
import re
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from mobilerun_functions import MailboxInfo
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
        "proxy": True,
        "tasks": True,
        "ai": True,
    },
}


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("*.py")), ids=lambda p: p.stem)
def test_every_example_inspects_with_its_literal_contract(path):
    result = subprocess.run(
        [sys.executable, "-m", "mobilerun_functions", "inspect", str(path)],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert doc["requires"] == EXPECTED_REQUIRES[path.stem]
    assert doc["warnings"] == []


def test_readme_links_every_example_and_bindings_file():
    readme = (ROOT / "README.md").read_text()
    links = re.findall(r"\]\((examples/[^)]+)\)", readme)
    assert links
    for link in links:
        assert (ROOT / link).is_file(), link
    assert {p.stem for p in EXAMPLES.glob("*.py")} == set(EXPECTED_REQUIRES)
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
        return [MailboxInfo("mailbox-demo", "signup@example.test", "signup")]

    async def get(self, id):
        assert id == "mailbox-demo"
        return FakeMailbox("signup@example.test")


@pytest.mark.usefixtures("offline")
@pytest.mark.parametrize(
    "name",
    [
        "hello",
        "ai_classify",
        "signup_mailbox",
        "many_accounts",
        "list_collections",
    ],
)
def test_non_device_examples_run_with_public_fakes(name):
    login = FakeCredential("com.example.app", "work", ["username", "password"])
    ai_client = AsyncMock()
    ai_client.__aenter__.return_value = ai_client
    ai_client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="support"))],
    )
    ports = {
        "hello": {},
        "ai_classify": {"ai": FakeAI()},
        "signup_mailbox": {"signup": FakeMailbox("signup@example.test")},
        "many_accounts": {
            "accounts": [login, FakeCredential("com.example.app", "shop", ["username"])],
            "pool": [FakeMailbox("signup@example.test"), FakeMailbox("shop@example.test")],
        },
        "list_collections": {"store": FakeCredentials([login]), "inboxes": FakeMailboxes()},
    }
    expected = {
        "hello": {"message": "Hello, world!"},
        "ai_classify": {"label": "support"},
        "signup_mailbox": {"address": "signup@example.test", "code_arrived": False},
        "many_accounts": {
            "accounts": ["work", "shop"],
            "addresses": ["signup@example.test", "shop@example.test"],
        },
        "list_collections": {
            "accounts": {"work": ["username", "password"]},
            "mailbox_ids": ["mailbox-demo"],
            "selected_account": "work",
            "selected_mailbox": "mailbox-demo",
        },
    }
    # FakeAI supplies settings, but its default OpenAI client would use the network.
    with patch.object(FakeAI, "openai", return_value=ai_client):
        envelope = run_script(EXAMPLES / f"{name}.py", {}, **ports[name])
    assert envelope["ok"] is True, envelope
    assert envelope["result"] == expected[name]


@pytest.mark.usefixtures("offline")
def test_signup_reports_arrival_without_exposing_the_code(capsys, caplog):
    mailbox = FakeMailbox("signup@example.test", codes=["482915"])
    envelope = run_script(EXAMPLES / "signup_mailbox.py", {}, signup=mailbox)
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
        ("support\n", "support"),
        ("unknown label", "other"),
    ],
)
def test_ai_classification_normalises_noncanonical_replies(reply, label):
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
    )
    with patch.object(FakeAI, "openai", return_value=client):
        envelope = run_script(EXAMPLES / "ai_classify.py", {}, ai=FakeAI())
    assert envelope["ok"] is True, envelope
    assert envelope["result"] == {"label": label}


def test_private_credentials_copy_is_ignored():
    try:
        checkout = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
    except FileNotFoundError:
        pytest.skip("git is unavailable")
    if checkout.returncode != 0 or checkout.stdout.strip() != "true":
        pytest.skip("not in a git checkout")
    result = subprocess.run(
        ["git", "check-ignore", "-q", "examples/credentials.yaml"],
        cwd=ROOT,
    )
    assert result.returncode == 0


@pytest.mark.parametrize(
    "path", sorted((EXAMPLES / "bindings").glob("*.yaml")), ids=lambda p: p.stem
)
def test_bindings_samples_match_their_script_slots(path):
    script = EXAMPLES / f"{path.stem}.py"
    result = subprocess.run(
        [sys.executable, "-m", "mobilerun_functions", "inspect", str(script)],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    slots = {slot["name"]: slot for slot in json.loads(result.stdout)["requires"]["slots"]}
    bindings = yaml.safe_load(path.read_text())
    assert isinstance(bindings, dict)
    assert bindings.keys() <= slots.keys()
    for name, slot in slots.items():
        singular = slot["kind"] in {"credential", "mailbox"}
        if singular:
            assert name in bindings
        elif name not in bindings:
            continue
        value = bindings[name]
        if isinstance(value, dict):
            assert slot["kind"] in {"credential", "credentials"}
            assert isinstance(value.get("file"), str) and value["file"].strip()
            if not singular:
                assert value.keys() == {"file"}
                continue
            key = "accounts" if slot["many"] else "account"
            assert value.keys() == {"file", key}
            value = value[key]
        assert singular, "collections accept only a local Credentials file source"
        refs = value if slot["many"] else [value]
        assert isinstance(refs, list)
        assert all(isinstance(ref, str) and ref.strip() for ref in refs)
