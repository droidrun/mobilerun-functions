"""Real generated SDK serialization against recorded response shapes, without network."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import sys
import threading
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from mobilerun_core import Credentials, Secret
from mobilerun_core.domains import Credential, DictCredentials, ResourceRef
from mobilerun_core.testing import FakeDevice
from mobilerun_sdk import AsyncMobilerun as SDKClient
from mobilerun_sdk.sdk import AsyncTaskManager
from mobilerun_sdk.types.task_get_status_response import TaskGetStatusResponse
from native_core import (
    CREDENTIAL_ID,
    FOCUSED_FIELD,
    credential,
    local_payload,
    phone_state,
    real_observation,
    spec_device,
)
from script_source import script_source
from test_bindings import source
from test_device import FakeCore

from mobilerun_functions import NotAvailableError, ref, wait_or_stop
from mobilerun_functions._internal.bindings import bind, bind_collection
from mobilerun_functions._internal.common import LoopOwner


@pytest.fixture
def sdk(monkeypatch):
    requests = []
    responses = deque()

    async def handle(request):
        request.extensions["loop"] = asyncio.get_running_loop()
        requests.append(request)
        status, payload = responses.popleft()
        return httpx.Response(status, json=payload)

    def client(**kwargs):
        return SDKClient(
            **kwargs, max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )

    monkeypatch.setattr("mobilerun_core.domains.cloud.CloudClient", client)
    monkeypatch.setenv("MOBILERUN_API_KEY", "test-key")
    monkeypatch.setenv("MOBILERUN_BASE_URL", "https://api.example.test/v1")
    monkeypatch.delenv("MOBILERUN_FUNCTIONS_ENV", raising=False)
    return responses, requests


@pytest.fixture
def core(monkeypatch):
    core = FakeCore()
    core.device.device_id = "dev-1"
    core.device.kind = "device"
    core.install(monkeypatch, client=False)
    return core


def focus_device(core):
    """The run's device shows a focused editable field of `com.example` (core's own facts)."""
    observation = real_observation(local_payload(phone_state(), FOCUSED_FIELD))
    core.device.observe.return_value = observation


MAILBOX_ID = "0b1c2d3e-4f50-4a61-8b72-93a4b5c6d7e8"
OTHER_MAILBOX_ID = "7a6b5c4d-3e2f-4a10-9b8c-7d6e5f4a3b2c"


def mailbox_item(mailbox_id=MAILBOX_ID, label="work", address="example@example.test"):
    return {
        "id": mailbox_id, "address": address, "billingMode": "rent",
        "cancelAtPeriodEnd": False, "createdAt": "2026-11-01T00:00:00Z",
        "inboundMessages": {"exhausted": False, "included": 100, "used": 0},
        "label": label, "provider": "matix", "status": "active",
    }


def mailbox_response(item=None):
    """One `GET /mailboxes/{id}` response, validated against the generated SDK type."""
    from mobilerun_sdk.types import MailboxRetrieveResponse

    payload = {"data": mailbox_item() if item is None else item}
    MailboxRetrieveResponse.model_validate(payload)
    return payload


def mailbox_page(*items, page=1, has_next=False):
    """One `GET /mailboxes` page; validated against the generated SDK type."""
    from mobilerun_sdk.types import MailboxListResponse

    payload = {"items": list(items), "pagination": {
        "hasNext": has_next, "hasPrev": page > 1, "page": page, "pages": page + has_next,
        "pageSize": 20, "total": len(items),
    }}
    MailboxListResponse.model_validate(payload)
    return payload


def credential_by_id(row):
    """One `GET /credentials/{id}` response: the credential's metadata row, no values."""
    return {"data": row}


SECOND_CREDENTIAL_ID = "7a6b5c4d-3e2f-4a10-9b8c-7d6e5f4a3b2c"


def id_read(credential_id=CREDENTIAL_ID):
    return ("GET", f"/v1/credentials/{credential_id}", {})


def field_read(credential_id=CREDENTIAL_ID, field="password", app="com.example"):
    path = f"/v1/credentials/{credential_id}/fields/{field}"
    return ("GET", path, {"app": app})


def credential_store(source, package, device=None, *, local=False):

    return bind_collection(
        source, Credential, LoopOwner(), package=package, run_device=device, local=local
    )


def package_reads(requests):
    return [(r.method, r.url.path, dict(r.url.params)) for r in requests]


def test_cloud_credentials_read_only_the_declared_packages(sdk, run_script, monkeypatch):
    from mobilerun_core.domains import cloud

    client = MagicMock(wraps=cloud.CloudClient)
    monkeypatch.setattr(cloud, "CloudClient", client)
    responses, requests = sdk
    responses.extend([
        (200, {"data": [credential()]}),
        (200, {"data": [credential("com.second", "other")]}),
        (200, credential_by_id(credential("com.second", "other"))),
    ])
    result = run_script(source(
        'vault: Credentials = binding(package="com.example")\n'
        'second: Credentials = binding(package="com.second")',
        'print([(info.info.credential_name, tuple(f.field_type for f in '
        'info.info.fields)) for info in [item async for item in ctx.vault.list()]])'
        f'\n    print((await ctx.second.get("{CREDENTIAL_ID}")).info.credential_name)',
    ), extra_args=["--cloud"])
    assert result.code == 0, result.err
    client.assert_called_once()
    assert result.out.splitlines() == ["[('work', ('password',))]", "other"]
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
        ("GET", "/v1/credentials/packages/com.second", {"values": "false"}),
        id_read(),
    ]
    assert requests[0].headers["authorization"] == "Bearer test-key"
    assert not responses


@pytest.mark.parametrize("status", [200, 403])
def test_field_reads_are_fresh_and_safe_at_debug(sdk, core, run_script, caplog, status):
    responses, requests = sdk
    caplog.set_level(logging.DEBUG)
    responses.extend([
        (200, {"data": [credential()]}),
        (200, credential_by_id(credential())),
        (200, {"data": credential(value="first-canary")}),
        (status, {"data": credential(value="second-canary")}),
    ])
    focus_device(core)
    result = run_script(source(
        'device: Device\nvault: Credential = binding(package="com.example")',
        'for _ in range(2):\n        await type_credential(ctx.device, ctx.vault, "password")',
    ), bindings={"vault": CREDENTIAL_ID}, extra_args=["--cloud", "--device-id", "dev-1"])
    assert result.code == (0 if status == 200 else 1)
    path = "/v1/credentials/packages/com.example"
    assert package_reads(requests) == [
        ("GET", path, {"values": "false"}),
        id_read(),
        field_read(),
        field_read(),
    ]
    typed = [call.args[0] for call in core.device.type_secret.await_args_list]
    assert all(isinstance(item, Secret) for item in typed)
    assert len(typed) == (2 if status == 200 else 1)
    assert typed[0].reveal() == "first-canary"
    if status == 200:
        assert typed[1].reveal() == "second-canary"
    else:
        assert "could not be read" in result.err
    assert "canary" not in caplog.text + result.out + result.err + json.dumps(result.envelope)
    core.device.type.assert_not_awaited()


@pytest.mark.parametrize("account,field,message", [
    (CREDENTIAL_ID, "username", "credential field not found"),
    (SECOND_CREDENTIAL_ID, "password", "credential not found"),
])
def test_missing_account_or_field_never_fetches_values(
    sdk, core, run_script, account, field, message
):
    responses, requests = sdk
    responses.append((200, {"data": [credential()] if account == CREDENTIAL_ID else []}))
    if account == CREDENTIAL_ID:
        responses.append((200, credential_by_id(credential())))
    focus_device(core)
    result = run_script(source(
        'device: Device\nvault: Credential = binding(package="com.example")',
        f'await type_credential(ctx.device, ctx.vault, "{field}")',
    ), bindings={"vault": account}, extra_args=["--cloud", "--device-id", "dev-1"])
    assert result.code == 1
    assert message in result.err
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
        *([id_read()] if account == CREDENTIAL_ID else []),
    ]
    core.device.type_secret.assert_not_awaited()


@pytest.mark.parametrize("missing", ["account", "field", "mismatch"])
def test_filtered_read_without_requested_field_is_safe(sdk, core, run_script, missing):
    responses, requests = sdk
    row = credential(value="unused-canary")
    if missing == "field":
        row["fields"] = []
    if missing == "mismatch":
        row["fields"][0]["fieldType"] = "username"
    responses.extend([
        (200, {"data": [credential()]}),
        (200, credential_by_id(credential())),
        (200, {"data": {} if missing == "account" else row}),
    ])
    focus_device(core)
    result = run_script(source(
        'device: Device\nvault: Credential = binding(package="com.example")',
        'await type_credential(ctx.device, ctx.vault, "password")',
    ), bindings={"vault": CREDENTIAL_ID}, extra_args=["--cloud", "--device-id", "dev-1"])
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.credentials credential field could not be read"
    )
    path = "/v1/credentials/packages/com.example"
    assert package_reads(requests) == [
        ("GET", path, {"values": "false"}),
        id_read(),
        field_read(),
    ]
    core.device.type_secret.assert_not_awaited()


@pytest.mark.parametrize("wait", [
    '(await ctx.email.wait_for_otp(sender="sender@example.test")).code',
    'await ctx.email.wait_for_code(sender="sender@example.test")',
])
def test_local_mailbox_reads_address_and_waits_for_otp(sdk, run_script, wait):
    responses, requests = sdk
    responses.extend([
        (200, mailbox_response()),
        (200, {"data": {
            "code": "001234", "confidence": "high", "messageId": "message-1",
            "receivedAt": "2026-11-24T12:00:00Z",
        }}),
    ])
    result = run_script(source(
        'email: Mailbox',
        f"print(ctx.email.address, {wait})",
    ), bindings={"email": MAILBOX_ID})
    assert result.code == 0, result.err
    assert result.out == "example@example.test 001234\n"
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", f"/v1/mailboxes/{MAILBOX_ID}"), ("GET", f"/v1/mailboxes/{MAILBOX_ID}/otp"),
    ]
    assert requests[1].url.params["sender"] == "sender@example.test"
    baseline = datetime.fromisoformat(requests[1].url.params["after"])
    assert baseline.utcoffset() == timedelta(0)
    assert abs(datetime.now(UTC) - baseline) < timedelta(minutes=1)


def test_local_mailbox_without_key_fails_before_main(sdk, monkeypatch, run_script):
    _, requests = sdk
    monkeypatch.delenv("MOBILERUN_API_KEY")
    monkeypatch.setitem(sys.modules, "mobilerun_core.domains.cloud", None)
    result = run_script(source('email: Mailbox', 'print("MAIN")'), bindings={"email": MAILBOX_ID})
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.email set MOBILERUN_API_KEY"
    )
    assert result.out == ""
    assert requests == []


def test_proxy_comes_from_the_device_alone(cloud_phone, run_script, monkeypatch):
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    cloud_phone.proxy_connected = True
    result = run_script(source(
        "device: Device", "print((await ctx.device.proxy_status()).connected)",
    ), extra_args=["--device-id", "dev-1"])
    assert result.code == 0, result.err
    assert result.out == "True\n"
    assert cloud_phone.actions("GET", "/devices/dev-1/proxy") == [None]
    assert all("/connect/proxies" not in path for _, path, _ in cloud_phone.requests)


def test_sync_main_mailbox_io_stays_on_the_runner_loop(sdk, run_script):
    responses, requests = sdk
    responses.extend([(200, mailbox_response()), (200, OTP_OK)])
    result = run_script(source(
        'email: Mailbox', 'print(asyncio.run(ctx.email.wait_for_otp()).code)',
        before="\nimport asyncio\n",
    ).replace("async def main", "def main"), bindings={"email": MAILBOX_ID})
    assert result.code == 0, result.err
    assert result.out == "0042\n"
    assert [request.url.path for request in requests] == [
        f"/v1/mailboxes/{MAILBOX_ID}", f"/v1/mailboxes/{MAILBOX_ID}/otp",
    ]
    assert len({request.extensions["loop"] for request in requests}) == 1


def message_page(*ids):
    return {"items": [
        {
            "id": id, "mailboxId": MAILBOX_ID, "receivedAt": "2026-11-25T12:00:00Z",
            "fromAddress": "noreply@example.test", "subject": "code", "preview": "Your code",
            "hasOtp": True,
        }
        for id in ids
    ], "nextCursor": None}


@pytest.mark.parametrize("through_collection", [False, True])
def test_mailbox_messages_are_read_on_the_runner_loop(sdk, run_script, through_collection):
    responses, requests = sdk
    if through_collection:
        responses.extend([
            (200, mailbox_page(mailbox_item())), (200, mailbox_response()),
            (200, message_page("m-1", "m-2")),
        ])
        fields = "inboxes: Mailboxes"
        read = (
            "    box = await ctx.inboxes.get(([item async for item in ctx.inboxes.list()])[0].id)\n"
            "    print([m.id for m in [item async for item in box.messages.list()]])"
        )
    else:
        responses.extend([(200, mailbox_response()), (200, message_page("m-1", "m-2"))])
        fields = "email: Mailbox"
        read = "    print([m.id for m in [item async for item in ctx.email.messages.list()]])"
    before = f"\nimport asyncio\n\nasync def read(ctx):\n{read}\n"
    result = run_script(
        source(fields, "asyncio.run(read(ctx))", before=before).replace(
            "async def main", "def main"
        ),
        bindings={} if through_collection else {"email": MAILBOX_ID},
    )
    assert result.code == 0, result.err
    assert result.out == "['m-1', 'm-2']\n"
    assert requests[-1].url.path == f"/v1/mailboxes/{MAILBOX_ID}/messages"
    assert len({request.extensions["loop"] for request in requests}) == 1


@pytest.mark.parametrize("mode", ["live", "dry_run", "verification"])
def test_proxy_only_reads_in_every_mode(cloud_phone, run_script, mode):
    cloud_phone.proxy_connected = False
    result = run_script(source(
        "device: Device", "print((await ctx.device.proxy_status()).connected)",
    ), extra_args=["--cloud", "--device-id", "dev-1", "--mode", mode])
    assert result.code == 0, result.err
    assert result.out == "False\n"
    assert cloud_phone.actions("GET", "/devices/dev-1/proxy") == [None]
    assert all(method == "GET" for method, _, _ in cloud_phone.requests)


def test_cloud_flag_defaults_to_public_base_url(sdk, monkeypatch, run_script):
    responses, requests = sdk
    monkeypatch.delenv("MOBILERUN_BASE_URL")
    responses.append((200, mailbox_response()))
    result = run_script(source('email: Mailbox'),
                        bindings={"email": MAILBOX_ID}, extra_args=["--cloud"])
    assert result.code == 0, result.err
    assert str(requests[0].url) == f"https://api.mobilerun.ai/v1/mailboxes/{MAILBOX_ID}"
    assert requests[0].headers["authorization"] == "Bearer test-key"


def test_tasks_run_and_poll_structured_output(sdk, core, run_script):
    responses, requests = sdk
    responses.extend([
        (200, {"id": "task-1", "status": "queued"}),
        (200, {
            "status": "completed", "terminal": True, "succeeded": True,
            "message": "done", "output": {"answer": "ready"}, "steps": 4,
        }),
    ])
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'run = await wait_or_stop(await ctx.tasks.run(task="read screen", '
        'device_id=ctx.device.id, output_schema=Answer, max_steps=8))\n'
        '    print(run.model_dump_json())',
        before='\nclass Answer(BaseModel):\n    answer: str\n',
    ), extra_args=["--cloud", "--device-id", "dev-1"])
    assert result.code == 0, result.err
    assert json.loads(result.out) == {
        **TaskGetStatusResponse(
            status="completed", terminal=True, succeeded=True, message="done",
            output={"answer": "ready"}, steps=4).model_dump(),
    }
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", "/v1/tasks"), ("GET", "/v1/tasks/task-1/status"),
    ]
    body = json.loads(requests[0].content)
    assert body["deviceId"] == "dev-1" and body["task"] == "read screen" and body["maxSteps"] == 8
    assert body["outputSchema"]["properties"]["answer"]["type"] == "string"


def test_invalid_task_output_preserves_owner_status(sdk, core, run_script):
    responses, _ = sdk
    responses.extend([
        (200, {"id": "task-1", "status": "queued"}),
        (200, {
            "status": "completed", "terminal": True, "succeeded": True,
            "output": {"passed": "invalid", "reason": "reason"},
        }),
    ])
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'run = await wait_or_stop(await ctx.tasks.run(task="ready", '
        'device_id=ctx.device.id, output_schema=Verdict))\n'
        '    print(run.model_dump_json())',
        before="\nclass Verdict(BaseModel):\n    passed: bool\n",
    ), extra_args=["--cloud", "--device-id", "dev-1"])
    assert result.code == 0, result.err
    execution = json.loads(result.out)
    assert execution["succeeded"] is True
    assert execution["output"] is not None
    assert execution["status"] == "completed"


def run_device(device_id="dev-1"):
    return spec_device(device_id)


def test_mailbox_polls_after_no_code_and_forwards_after(sdk, monkeypatch, run_script):
    from unittest.mock import AsyncMock

    responses, requests = sdk
    responses.extend([
        (200, mailbox_response()),
        (204, None),
        (200, {"data": {
            "code": "0007", "confidence": "high", "messageId": "message-1",
            "receivedAt": "2026-11-24T12:00:00Z",
        }}),
    ])
    pause = AsyncMock()
    monkeypatch.setattr("anyio.sleep", pause)
    result = run_script(source(
        'email: Mailbox',
        'print((await ctx.email.wait_for_otp(after=datetime(2026, 11, 24, tzinfo=UTC))).code)',
        before="\nfrom datetime import UTC, datetime\n",
    ), bindings={"email": MAILBOX_ID})
    assert result.code == 0, result.err
    assert result.out == "0007\n"
    assert [request.url.path for request in requests] == [
        f"/v1/mailboxes/{MAILBOX_ID}",
        f"/v1/mailboxes/{MAILBOX_ID}/otp",
        f"/v1/mailboxes/{MAILBOX_ID}/otp",
    ]
    assert requests[2].url.params["after"] == "2026-11-24T00:00:00+00:00"
    pause.assert_awaited_once_with(1)


OTP_OK = {"data": {
    "code": "0042", "confidence": "high", "messageId": "message-1",
    "receivedAt": "2026-11-25T12:00:00Z",
}}

@pytest.mark.parametrize("status", [401, 404])
def test_binding_api_status_error_names_field_without_body(sdk, run_script, status):
    responses, requests = sdk
    responses.append((status, {"detail": "vault-secret"}))
    result = run_script(source('inbox: Mailbox', 'print("MAIN")'), bindings={"inbox": MAILBOX_ID})
    assert result.code == 1
    reason = "not found" if status == 404 else f"API returned {status}"
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.inbox {reason}"
    assert result.out == ""
    assert len(requests) == 1
    assert "vault-secret" not in result.err + json.dumps(result.envelope)


def test_missing_sdk_names_binding_and_install_extra(sdk, monkeypatch, run_script):
    _, requests = sdk
    monkeypatch.setitem(sys.modules, "mobilerun_core.domains.cloud", None)
    result = run_script(source('inbox: Mailbox'), bindings={"inbox": MAILBOX_ID})
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.inbox install mobilerun-functions[device]"
    )
    assert requests == []


def test_local_proxy_fails_before_building_any_client(sdk, monkeypatch, run_script):
    _, requests = sdk
    built = []
    monkeypatch.setattr("mobilerun_core.domains.cloud.CloudClient", lambda **kw: built.append(kw))
    result = run_script(source(
        'device: Device\nproxy: Proxy',
        'print("MAIN")',
    ), extra_args=["--device-target", "local", "--device-id", "emulator-5554"])
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.proxy add 'proxy: PROXY_ID' to --bindings-file"
    )
    assert built == [] and requests == []
    assert result.out == ""


def test_local_mailbox_defaults_to_public_api(sdk, monkeypatch, run_script):
    responses, requests = sdk
    monkeypatch.delenv("MOBILERUN_BASE_URL")
    responses.append((200, mailbox_response()))
    result = run_script(source('email: Mailbox'), bindings={"email": MAILBOX_ID})
    assert result.code == 0, result.err
    assert str(requests[0].url) == f"https://api.mobilerun.ai/v1/mailboxes/{MAILBOX_ID}"


def test_credential_read_failure_remains_opaque_and_names_binding(sdk, run_script):
    responses, requests = sdk
    payload = credential()
    payload["fields"] = None
    payload["sensitive"] = "vault-secret"
    responses.append((200, {"data": [payload]}))
    result = run_script(source('vault: Credential = binding(package="com.example")'),
                        bindings={"vault": CREDENTIAL_ID}, extra_args=["--cloud"])
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.vault binding could not be resolved"
    )
    assert "vault-secret" not in result.err + json.dumps(result.envelope)
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
    ]


# run-scoped tasks (platform)


def run_task(status="pending", **fields):
    return {"data": {
        "id": "run-task-1", "runId": "run-1", "status": status, "taskId": None,
        "succeeded": None, "message": None, "output": None, "steps": None, **fields,
    }}


@pytest.fixture
def platform(sdk, core, monkeypatch):
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    return sdk


PLATFORM_ARGS = ["--run-id", "run-1", "--device-id", "dev-1"]


def tasks_script(call_args=""):
    extra = f", {call_args}" if call_args else ""
    return source(
        "device: Device\ntasks: Tasks",
        'print((await wait_or_stop(await ctx.tasks.run(task="read screen", '
        f'device_id=ctx.device.id{extra}))).model_dump_json())',
        before="\nclass Answer(BaseModel):\n    answer: str\n",
    )


def test_platform_tasks_go_through_the_run_routes_and_poll(platform, run_script):
    responses, requests = platform
    responses.extend([
        (202, run_task()),
        (200, run_task("running")),
        (200, run_task(
            "completed", succeeded=True, message="done", output={"answer": "ready"}, steps=4,
            taskId="task-9",
        )),
    ])
    result = run_script(tasks_script("output_schema=Answer, max_steps=8"), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    assert json.loads(result.out) == {
        **TaskGetStatusResponse(
            status="completed", terminal=True, succeeded=True, message="done",
            output={"answer": "ready"}, steps=4).model_dump(),
    }
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", "/v1/compute/runs/run-1/tasks"),
        ("GET", "/v1/compute/runs/run-1/tasks/run-task-1"),
        ("GET", "/v1/compute/runs/run-1/tasks/run-task-1"),
    ]
    assert requests[0].headers["authorization"] == "Bearer test-key"
    body = json.loads(requests[0].content)
    assert body["outputSchema"]["properties"]["answer"]["type"] == "string"
    assert {key: body[key] for key in ("task", "deviceId", "maxSteps")} == {
        "task": "read screen", "deviceId": "dev-1", "maxSteps": 8,
    }
    assert set(body) == {"task", "deviceId", "outputSchema", "maxSteps"}


def test_platform_task_without_a_public_task_returns_the_owner_failure(platform, run_script):
    responses, _ = platform
    lost = run_task("failed", succeeded=False, message="lost")
    responses.extend([(202, run_task()), (200, lost)])
    result = run_script(tasks_script(), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    assert json.loads(result.out)["status"] == "failed"
    assert json.loads(result.out)["succeeded"] is False


def test_platform_task_key_is_new_per_call(platform, run_script):
    responses, requests = platform
    finished = run_task("completed", succeeded=True)
    responses.extend([(202, run_task()), (200, finished), (202, run_task()), (200, finished)])
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'await wait_or_stop(await ctx.tasks.run(task="first", device_id=ctx.device.id))\n'
        '    await wait_or_stop(await ctx.tasks.run(task="second", device_id=ctx.device.id))',
    ), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    keys = [r.headers["idempotency-key"] for r in requests if r.method == "POST"]
    assert len(keys) == 2 and keys[0] != keys[1]
    assert all(uuid.UUID(key).version == 4 for key in keys)
    assert all("idempotency-key" not in r.headers for r in requests if r.method == "GET")


@pytest.mark.parametrize("timeout,expected", [(1, 1), (11, 11), (2700, 2700)])
def test_platform_task_execution_timeout_is_sent_to_the_owner(
    platform, run_script, timeout, expected
):
    responses, requests = platform
    responses.extend([(202, run_task()), (200, run_task("completed", succeeded=True))])
    result = run_script(tasks_script(f"execution_timeout={timeout}"), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    assert json.loads(requests[0].content)["timeoutS"] == expected


def test_platform_task_execution_timeout_accepts_one_second(platform, run_script):
    responses, requests = platform
    responses.extend([(202, run_task()), (200, run_task("completed", succeeded=True))])
    result = run_script(tasks_script("execution_timeout=1"), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    assert json.loads(requests[0].content)["timeoutS"] == 1


def test_platform_task_without_timeout_sends_no_limit(platform, run_script):
    responses, requests = platform
    responses.extend([(202, run_task()), (200, run_task("completed", succeeded=True))])
    result = run_script(tasks_script(), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    assert "timeoutS" not in json.loads(requests[0].content)


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_platform_task_ends_on_every_terminal_status(platform, run_script, status):
    responses, requests = platform
    responses.extend([
        (202, run_task()),
        (200, run_task(status, succeeded=False, message="stopped")),
    ])
    result = run_script(tasks_script(), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    execution = json.loads(result.out)
    assert execution["succeeded"] is False and execution["message"] == "stopped"
    assert len(requests) == 2


def test_platform_invalid_task_output_preserves_owner_status(platform, run_script):
    responses, _ = platform
    responses.extend([
        (202, run_task()),
        (200, run_task("completed", succeeded=True, output={"answer": 1})),
    ])
    result = run_script(tasks_script("output_schema=Answer"), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    execution = json.loads(result.out)
    assert execution["succeeded"] is True
    assert execution["output"] is not None
    assert execution["status"] == "completed"


@pytest.mark.parametrize("code,status", [
    ("device_lease_not_held", 409), ("tasks_not_declared", 403), ("run_not_active", 409),
    ("device_not_in_run", 422),
])
@pytest.mark.parametrize("call", [
    tasks_script(),
    source("device: Device\ntasks: Tasks", 'await ctx.tasks.run("check", device=ctx.device)'),
])
def test_platform_task_refusals_become_not_available(platform, run_script, code, status, call):
    responses, requests = platform
    responses.append((status, {"code": code, "message": "refused"}))
    result = run_script(call, extra_args=PLATFORM_ARGS)
    assert result.code == 1
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.tasks {code}"
    assert len(requests) == 1


def test_platform_run_id_is_a_path_segment_not_a_path(platform, run_script):
    responses, requests = platform
    responses.extend([(202, run_task()), (200, run_task("completed", succeeded=True))])
    result = run_script(tasks_script(), extra_args=[
        "--run-id", "run/../x?y", "--device-id", "dev-1",
    ])
    assert result.code == 0, result.err
    assert [request.url.raw_path for request in requests] == [
        b"/v1/compute/runs/run%2F..%2Fx%3Fy/tasks",
        b"/v1/compute/runs/run%2F..%2Fx%3Fy/tasks/run-task-1",
    ]


def test_platform_task_id_from_the_server_is_a_path_segment(platform, run_script):
    responses, requests = platform
    responses.extend([
        (202, run_task(id="a/../b")), (200, run_task("completed", succeeded=True, id="a/../b")),
    ])
    result = run_script(tasks_script(), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    assert requests[1].url.raw_path == b"/v1/compute/runs/run-1/tasks/a%2F..%2Fb"


@pytest.mark.parametrize("run_id", ["..", "."])
def test_platform_dot_segment_run_id_is_refused_before_any_call(platform, run_script, run_id):
    _, requests = platform
    result = run_script(tasks_script(), extra_args=["--run-id", run_id, "--device-id", "dev-1"])
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.tasks run or task id is not a valid path segment"
    )
    assert requests == []


def test_platform_other_task_errors_are_not_reported_as_unavailable(platform, run_script):
    responses, _ = platform
    responses.append((429, {"code": "run_task_limit", "message": "limit"}))
    result = run_script(tasks_script(), extra_args=PLATFORM_ARGS)
    assert result.code == 1
    assert "NotAvailableError" not in result.envelope["error"]["message"]


def test_platform_task_deadline_spans_polling_and_cancels_the_run_task(monkeypatch):
    import importlib

    from mobilerun_functions._internal.tasks import RunTasks

    monkeypatch.setattr(
        importlib.import_module("mobilerun_core.domains.tasks.wait_or_stop"),
        "TASK_POLL_INTERVAL_S",
        0.01,
    )
    requests = []

    async def handle(request):
        requests.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(202, json=run_task())
        return httpx.Response(200, json=run_task("running"))

    async def exercise():
        client = SDKClient(
            api_key="test-key", base_url="https://api.example.test/v1", max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )
        device = run_device()
        with pytest.raises(TimeoutError):
            await wait_or_stop(await RunTasks(client, device, "run-1").run(
                task="read screen", device_id=device.id), timeout=0.1)

    asyncio.run(exercise())
    task_path = "/v1/compute/runs/run-1/tasks/run-task-1"
    assert requests[0] == ("POST", "/v1/compute/runs/run-1/tasks")
    assert requests[1:-1].count(("GET", task_path)) >= 2
    assert requests[-1] == ("POST", f"{task_path}/cancel")


def test_cloud_flag_keeps_public_tasks_even_with_the_platform_signal(platform, run_script):
    responses, requests = platform
    responses.extend([
        (200, {"id": "task-1", "status": "queued"}),
        (200, {"status": "completed", "terminal": True}),
    ])
    result = run_script(tasks_script(), extra_args=["--cloud", *PLATFORM_ARGS])
    assert result.code == 0, result.err
    assert [request.url.path for request in requests] == ["/v1/tasks", "/v1/tasks/task-1/status"]
    assert json.loads(requests[0].content)["deviceId"] == "dev-1"


@pytest.mark.parametrize("extra_args", [["--cloud", "--device-id", "dev-1"], PLATFORM_ARGS])
def test_task_on_another_device_fails_before_any_call(platform, run_script, extra_args):
    _, requests = platform
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'await wait_or_stop(await ctx.tasks.run(task="read screen", device_id="another-device"))',
    ), extra_args=extra_args)
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.tasks device is not the run's device"
    )
    assert requests == []


@pytest.mark.parametrize("extra_args", [["--cloud", "--device-id", "dev-1"], PLATFORM_ARGS])
def test_task_refuses_an_object_instead_of_a_device_id_before_any_call(
    platform, core, run_script, extra_args
):
    _, requests = platform
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        "from unittest.mock import AsyncMock\n"
        "    other = AsyncMock(spec=Device)\n"
        "    other.device_id = ctx.device.device_id\n"
        '    await wait_or_stop(await ctx.tasks.run(task="read screen", device_id=other))',
    ), extra_args=extra_args)
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.tasks device is not the run's device"
    )
    assert requests == []


@pytest.mark.parametrize("extra_args,replies", [
    (["--cloud", "--device-id", "dev-1"],
     [(200, {"id": "task-1", "status": "queued"}),
      (200, {"status": "completed", "terminal": True})]),
    (PLATFORM_ARGS, [(202, run_task()), (200, run_task("completed", succeeded=True))]),
], ids=["cloud", "platform"])
def test_tasks_route_by_the_native_device_id_not_the_observation_id(
    platform, core, run_script, extra_args, replies
):
    responses, requests = platform
    responses.extend(replies)
    core.device = FakeDevice.build("routed-7")  # its observation carries another id
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        "observation = await ctx.device.observe()\n"
        '    assert observation.device_id != "routed-7"\n'
        '    await wait_or_stop(await ctx.tasks.run(task="read screen", device_id=ctx.device.id))',
    ), extra_args=extra_args)
    assert result.code == 0, result.err
    assert json.loads(requests[0].content)["deviceId"] == "routed-7"


def test_the_same_handle_keeps_working_after_a_run_task_and_no_lease_call_is_made(
    platform, core, run_script
):
    responses, requests = platform
    responses.extend([(202, run_task()), (200, run_task("completed", succeeded=True))])
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'await wait_or_stop(await ctx.tasks.run(task="read screen", device_id=ctx.device.id))\n'
        "    await ctx.device.tap(1, 2)",
    ), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    core.device.tap.assert_awaited_once_with(1, 2)
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", "/v1/compute/runs/run-1/tasks"),
        ("GET", "/v1/compute/runs/run-1/tasks/run-task-1"),
    ]


@pytest.mark.parametrize("code,status", [
    ("device_lease_not_held", 409), ("device_not_in_run", 422),
])
def test_a_lease_refusal_is_passed_through_and_the_handle_stays_usable(
    platform, core, run_script, code, status
):
    responses, _ = platform
    responses.append((status, {"code": code, "message": "refused"}))
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        "try:\n"
        '        await wait_or_stop(await ctx.tasks.run(task="read screen", '
        'device_id=ctx.device.id))\n'
        "    except Exception as exc:\n"
        "        print(exc)\n"
        "    await ctx.device.tap(1, 2)",
    ), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    assert result.out == f"ctx.tasks {code}\n"
    core.device.tap.assert_awaited_once_with(1, 2)


def test_tasks_may_be_declared_before_the_device(sdk, core, run_script):
    responses, requests = sdk
    responses.extend([
        (200, {"id": "task-1", "status": "queued"}),
        (200, {"status": "completed", "terminal": True}),
    ])
    result = run_script(source(
        "tasks: Tasks\ndevice: Device", 'await wait_or_stop(await '
                                        'ctx.tasks.run(task="x", '
                                        'device_id=ctx.device.id))',
    ), extra_args=["--cloud", "--device-id", "dev-1"])
    assert result.code == 0, result.err
    assert json.loads(requests[0].content)["deviceId"] == "dev-1"


# ctx.ai


AI_SCRIPT = 'print(ctx.ai.base_url, ctx.ai.api_key)'


def test_local_ai_uses_the_users_key_and_resolves_without_network(sdk, run_script):
    _, requests = sdk
    result = run_script(source("ai: AI", AI_SCRIPT))
    assert result.code == 0, result.err
    assert result.out == "https://api.example.test/v1/ai test-key\n"
    assert requests == []


def test_local_ai_defaults_to_the_public_gateway(sdk, monkeypatch, run_script):
    monkeypatch.delenv("MOBILERUN_BASE_URL")
    result = run_script(source("ai: AI", AI_SCRIPT))
    assert result.code == 0, result.err
    assert result.out == "https://api.mobilerun.ai/v1/ai test-key\n"


def test_platform_ai_uses_the_injected_base_url_and_placeholder_key(sdk, monkeypatch, run_script):
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    monkeypatch.setenv("MOBILERUN_BASE_URL", "https://api.dev.example.test/v1/")
    monkeypatch.setenv("MOBILERUN_API_KEY", "placeholder-key")
    result = run_script(source("ai: AI", AI_SCRIPT))
    assert result.code == 0, result.err
    assert result.out == "https://api.dev.example.test/v1/ai placeholder-key\n"


def test_cloud_flag_ai_is_the_same_gateway(sdk, monkeypatch, run_script):
    monkeypatch.delenv("MOBILERUN_BASE_URL")
    result = run_script(source("ai: AI", AI_SCRIPT), extra_args=["--cloud"])
    assert result.code == 0, result.err
    assert result.out == "https://api.mobilerun.ai/v1/ai test-key\n"


@pytest.mark.parametrize("platform_env", [None, "cloud"])
def test_ai_without_key_fails_before_main(sdk, monkeypatch, run_script, platform_env):
    if platform_env:
        monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", platform_env)
    monkeypatch.delenv("MOBILERUN_API_KEY")
    result = run_script(source("ai: AI", 'print("MAIN")'))
    assert result.code == 1
    assert result.envelope["error"]["message"] == "NotAvailableError: ctx.ai set MOBILERUN_API_KEY"
    assert result.out == ""


def test_platform_ai_without_base_url_fails_before_main(sdk, monkeypatch, run_script):
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    monkeypatch.delenv("MOBILERUN_BASE_URL")
    result = run_script(source("ai: AI", 'print("MAIN")'))
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.ai set MOBILERUN_BASE_URL"
    )


def test_ai_does_not_need_the_device_sdk(sdk, monkeypatch, run_script):
    monkeypatch.setitem(sys.modules, "mobilerun_core.domains.cloud", None)
    result = run_script(source("ai: AI", AI_SCRIPT))
    assert result.code == 0, result.err


def test_ai_openai_returns_a_client_for_the_gateway(sdk, run_script):
    result = run_script(source(
        "ai: AI",
        'c = ctx.ai.openai(); print(type(c).__name__, c.base_url, c.api_key)',
    ))
    assert result.code == 0, result.err
    assert result.out == "AsyncOpenAI https://api.example.test/v1/ai/ test-key\n"


def test_ai_openai_names_the_extra_when_it_is_missing(sdk, monkeypatch, run_script):
    monkeypatch.setitem(sys.modules, "openai", None)
    result = run_script(source("ai: AI", "ctx.ai.openai()"))
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.ai install mobilerun-functions[ai]"
    )


def test_ai_adapter_repr_hides_the_key():
    from mobilerun_functions._internal.ai import AIAdapter

    text = repr(AIAdapter("https://api.example.test/v1", "secret-key"))
    assert "secret-key" not in text
    assert "https://api.example.test/v1" in text


def test_old_name_is_gone(sdk, run_script):
    old = "l" + "lm"
    result = run_script(source(f"{old}: {old.upper()}", 'print("MAIN")'))
    assert result.code != 0
    assert "MAIN" not in result.out
    ai = run_script(source("ai: AI", AI_SCRIPT))
    assert f"/v1/{old}" not in ai.out
    assert "/v1/ai" in ai.out


def test_resources_come_from_the_declaration_not_from_input(sdk, core, run_script):
    responses, requests = sdk
    decoy = "11111111-2222-4333-8444-555555555555"
    responses.append((200, mailbox_response()))
    result = run_script(
        source("device: Device\nemail: Mailbox", 'print("MAIN")'),
        {"mailbox_id": decoy, "proxy_id": decoy},
        bindings={"email": MAILBOX_ID}, extra_args=["--cloud", "--device-id", "dev-1"],
    )
    assert result.code == 0, result.err
    assert [request.url.path for request in requests] == [f"/v1/mailboxes/{MAILBOX_ID}"]
    assert decoy not in "".join(str(request.url) + request.content.decode() for request in requests)


def test_old_proxy_declaration_cannot_infer_account_access(sdk, monkeypatch, run_script):
    _, requests = sdk
    built = []
    monkeypatch.setattr("mobilerun_core.domains.cloud.CloudClient", lambda **kw: built.append(kw))
    result = run_script(
        source("device: Device\nemail: Mailbox\nproxy: Proxy", 'print("MAIN")'),
        {"proxy_id": "p1"}, bindings={"email": MAILBOX_ID}, extra_args=CLOUD_DEVICE_ARGS,
    )
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.proxy add 'proxy: PROXY_ID' to --bindings-file"
    )
    assert built == [] and requests == []


def test_mailbox_collection_pages_and_selected_order(sdk, run_script):
    responses, requests = sdk
    first = mailbox_item()
    other = mailbox_item(OTHER_MAILBOX_ID, None, "other@example.test")
    responses.extend([
        (200, mailbox_response(other)), (200, mailbox_response(first)),
        (200, mailbox_page(first, has_next=True)),
        (200, mailbox_page(other, page=2)), (200, mailbox_response(other)),
    ])
    result = run_script(source(
        "pool: list[Mailbox]\ninboxes: Mailboxes",
        "from mobilerun_sdk.sdk import AsyncMailbox\n    print([m.address for m in ctx.pool])"
        "\n    boxes = [item async for item in ctx.inboxes.list()]"
        "\n    assert all(box.info is not None for box in boxes)"
        "\n    print([(box.id, box.address, box.info.label) for box in boxes])"
        "\n    print((await ctx.inboxes.get(boxes[1].id)).address)",
    ), bindings={"pool": [OTHER_MAILBOX_ID, MAILBOX_ID]})
    assert result.code == 0, result.err
    assert result.out.splitlines() == [
        "['other@example.test', 'example@example.test']",
        str([(row["id"], row["address"], row["label"]) for row in (first, other)]),
        "other@example.test",
    ]
    assert [r.url.params.get("page") for r in requests] == [None, None, None, "2", None]


# run files and artifacts (platform)

RUN_ID = "5f0c3d7e-8a1b-4c2d-9e3f-4a5b6c7d8e9f"
FILE_ID = "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a"
OTHER_FILE_ID = "0a1b2c3d-4e5f-4a6b-8c7d-8e9f0a1b2c3d"
THIRD_FILE_ID = "7e6d5c4b-3a29-4817-9605-f4e3d2c1b0a9"
RUN_ARGS = ["--run-id", RUN_ID]
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SIGNED = {"content-type": XLSX_MIME, "content-length": "7", "if-none-match": "*"}
SIGNED_ABC = {"content-type": "text/plain", "content-length": "3"}
CREATE_ONLY_ABC = {**SIGNED_ABC, "if-none-match": "*"}
FILES_PATH = f"/v1/compute/runs/{RUN_ID}/files"
OUTPUTS_BEFORE = """
import io
import json
from mobilerun_functions import (
    ArtifactRef, File, FileUploadError, NotAvailableError, RunOutputError,
)
"""


def api_file(status="pending", file_id=FILE_ID, **fields):
    """The File of sandbox-api's openapi.json (8a472ba), `POST /compute/runs/{runId}/files`."""
    return {
        "id": file_id, "purpose": "sandbox_run_output", "filename": "kunden.xlsx",
        "mimeType": XLSX_MIME, "sizeBytes": 7, "md5": None, "status": status,
        "attachedTo": {"type": "run", "id": RUN_ID}, "source": "user", "createdBy": None,
        "billed": False, "createdAt": "2026-12-02T10:00:00.000Z",
        "expiresAt": "2026-12-09T10:00:00.000Z", "deletedAt": None, "deleteReason": None,
        "url": f"/v1/files/{file_id}", **fields,
    }


def created(url, headers=None):
    upload = None if url is None else {
        "method": "PUT", "url": url, "headers": SIGNED if headers is None else headers,
        "expiresAt": "2026-12-02T10:15:00.000Z",
    }
    return (201, {"data": {"file": api_file(), "upload": upload}})


def confirmed():
    return (200, {"data": api_file("ready")})


def outputs_script(body, *, is_async=True):
    return script_source(body, ret="None", is_async=is_async, before=OUTPUTS_BEFORE)


class UploadServer:
    """The signed address: records each PUT as the wire carried it."""

    def __init__(self):
        self.requests = []
        self.replies = deque()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_PUT(self):
                headers = {key.lower(): value for key, value in self.headers.items()}
                length = int(headers.get("content-length", 0))
                body = self.rfile.read(length) if "transfer-encoding" not in headers else None
                outer.requests.append({"path": self.path, "headers": headers, "body": body})
                status, reply_headers = outer.replies.popleft() if outer.replies else (200, {})
                self.send_response(status)
                for key, value in reply_headers.items():
                    self.send_header(key, value)
                self.send_header("content-length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, path="/object?sig=signed-secret"):
        return f"http://127.0.0.1:{self._server.server_port}{path}"

    def close(self):
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def upload_server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    server = UploadServer()
    yield server
    server.close()


@pytest.fixture
def hosted(sdk, upload_server, monkeypatch):
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    return sdk


def closed_port_url():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}/object?sig=signed-secret"


def test_upload_creates_puts_with_the_signed_headers_and_confirms(
    hosted, upload_server, run_script
):
    responses, requests = hosted
    responses.extend([created(upload_server.url()), confirmed()])
    result = run_script(outputs_script(f"""
        file = await ctx.files.upload("kunden.xlsx", "{XLSX_MIME}", b"PK-xlsx")
        print(file.model_dump_json(by_alias=True))
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", FILES_PATH), ("POST", f"{FILES_PATH}/{FILE_ID}/confirm"),
    ]
    assert json.loads(requests[0].content) == {
        "filename": "kunden.xlsx", "mimeType": XLSX_MIME, "sizeBytes": 7,
    }
    assert requests[0].headers["authorization"] == "Bearer test-key"
    assert re.fullmatch(r"[\x21-\x7e]{1,255}", requests[0].headers["idempotency-key"])
    (put,) = upload_server.requests
    assert put["path"] == "/object?sig=signed-secret"
    assert put["body"] == b"PK-xlsx"
    assert {key: put["headers"][key] for key in SIGNED} == SIGNED
    assert "authorization" not in put["headers"] and "test-key" not in str(put["headers"])
    file = json.loads(result.out)
    assert (file["id"], file["status"], file["expiresAt"]) == (
        FILE_ID, "ready", "2026-12-09T10:00:00Z",
    )


def test_upload_after_the_bytes_are_stored_skips_the_put_and_confirms(
    hosted, upload_server, run_script
):
    responses, requests = hosted
    responses.extend([created(None), confirmed()])
    result = run_script(outputs_script(f"""
        file = await ctx.files.upload("kunden.xlsx", "{XLSX_MIME}", b"PK-xlsx")
        print(file.id)
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert result.out == f"{FILE_ID}\n"
    assert upload_server.requests == []
    assert [request.url.path for request in requests][-1] == f"{FILES_PATH}/{FILE_ID}/confirm"


def test_a_failed_put_is_typed_and_a_retry_with_its_key_repeats_the_same_create(
    hosted, upload_server, run_script
):
    responses, requests = hosted
    upload_server.replies.append((500, {}))
    responses.extend([
        created(upload_server.url(), SIGNED_ABC), created(upload_server.url(), SIGNED_ABC),
        confirmed(),
    ])
    result = run_script(outputs_script("""
        try:
            await ctx.files.upload("a.txt", "text/plain", b"abc")
        except FileUploadError as error:
            failure = [error.idempotency_key, error.status_code, error.code, str(error)]
        file = await ctx.files.upload("a.txt", "text/plain", b"abc", idempotency_key=failure[0])
        print(json.dumps([failure, file.id]))
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    (key, status, code, message), file_id = json.loads(result.out)
    assert (status, code, file_id) == (500, "file_upload_failed", FILE_ID)
    assert "signed-secret" not in message
    first, second = requests[0], requests[1]
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"] == key
    assert first.content == second.content
    assert [put["body"] for put in upload_server.requests] == [b"abc", b"abc"]


def test_a_create_only_target_that_already_holds_the_bytes_goes_on_to_confirm(
    hosted, upload_server, run_script
):
    responses, requests = hosted
    upload_server.replies.extend([(500, {}), (412, {})])  # bytes stored, first answer lost
    responses.extend([
        created(upload_server.url(), CREATE_ONLY_ABC),
        created(upload_server.url(), CREATE_ONLY_ABC),
        confirmed(),
    ])
    result = run_script(outputs_script("""
        try:
            await ctx.files.upload("a.txt", "text/plain", b"abc")
        except FileUploadError as error:
            key = error.idempotency_key
        file = await ctx.files.upload("a.txt", "text/plain", b"abc", idempotency_key=key)
        print(file.id)
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert result.out == f"{FILE_ID}\n"
    assert [request.url.path for request in requests] == [
        FILES_PATH, FILES_PATH, f"{FILES_PATH}/{FILE_ID}/confirm",
    ]
    assert requests[0].headers["idempotency-key"] == requests[1].headers["idempotency-key"]
    assert len(upload_server.requests) == 2


def test_a_412_from_a_target_that_is_not_create_only_is_a_failed_upload(
    hosted, upload_server, run_script
):
    responses, requests = hosted
    upload_server.replies.append((412, {}))
    responses.append(created(upload_server.url(), SIGNED_ABC))
    result = run_script(outputs_script("""
        try:
            await ctx.files.upload("a.txt", "text/plain", b"abc")
        except FileUploadError as error:
            print(error.status_code)
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert result.out == "412\n"
    assert len(requests) == 1


def test_a_retry_with_the_same_open_file_repeats_the_same_size_key_and_bytes(
    hosted, upload_server, run_script
):
    responses, requests = hosted
    upload_server.replies.append((500, {}))
    responses.extend([
        created(upload_server.url(), SIGNED_ABC), created(upload_server.url(), SIGNED_ABC),
        confirmed(),
    ])
    result = run_script(outputs_script("""
        handle = io.BytesIO(b"HEADabc")
        handle.seek(4)
        try:
            await ctx.files.upload("a.txt", "text/plain", handle)
        except FileUploadError as error:
            key = error.idempotency_key
        position = handle.tell()
        file = await ctx.files.upload("a.txt", "text/plain", handle, idempotency_key=key)
        print(json.dumps([position, file.id]))
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert json.loads(result.out) == [4, FILE_ID]
    first, second = requests[0], requests[1]
    assert first.content == second.content
    assert json.loads(first.content)["sizeBytes"] == 3
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"]
    assert [put["body"] for put in upload_server.requests] == [b"abc", b"abc"]


def test_a_put_that_cannot_connect_is_typed_and_never_names_the_signed_address(
    hosted, run_script
):
    responses, _ = hosted
    responses.append(created(closed_port_url(), SIGNED_ABC))
    result = run_script(outputs_script("""
        try:
            await ctx.files.upload("a.txt", "text/plain", b"abc")
        except FileUploadError as error:
            print(json.dumps([error.status_code, str(error)]))
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    status, message = json.loads(result.out)
    assert status is None and "ConnectError" in message
    assert "signed-secret" not in message + result.err and "127.0.0.1" not in message


def test_a_redirect_from_the_signed_address_is_not_followed(hosted, upload_server, run_script):
    responses, _ = hosted
    upload_server.replies.append((307, {"Location": upload_server.url("/elsewhere")}))
    responses.append(created(upload_server.url(), SIGNED_ABC))
    result = run_script(outputs_script("""
        try:
            await ctx.files.upload("a.txt", "text/plain", b"abc")
        except FileUploadError as error:
            print(error.status_code)
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert result.out == "307\n"
    assert [put["path"] for put in upload_server.requests] == ["/object?sig=signed-secret"]


def test_a_file_is_streamed_with_its_length_when_the_signed_headers_have_none(
    hosted, upload_server, run_script
):
    size = 3 * 1024 * 1024 + 1
    responses, requests = hosted
    responses.extend([
        created(upload_server.url(), {"content-type": "application/octet-stream"}), confirmed(),
    ])
    result = run_script(outputs_script(f"""
        data = b"z" * {size}
        await ctx.files.upload("big.bin", "application/octet-stream", io.BytesIO(data))
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert json.loads(requests[0].content)["sizeBytes"] == size
    (put,) = upload_server.requests
    assert put["headers"]["content-length"] == str(size)
    assert "transfer-encoding" not in put["headers"]
    assert put["body"] == b"z" * size


def test_every_upload_gets_its_own_key_unless_the_caller_gives_one(
    hosted, upload_server, run_script
):
    responses, requests = hosted
    for _ in range(3):
        responses.extend([created(None), confirmed()])
    result = run_script(outputs_script("""
        await ctx.files.upload("a.txt", "text/plain", b"abc")
        await ctx.files.upload("a.txt", "text/plain", b"abc")
        await ctx.files.upload("a.txt", "text/plain", b"abc", idempotency_key="my-key-1")
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    keys = [request.headers["idempotency-key"] for request in requests if "confirm" not in
            request.url.path]
    assert keys[0] != keys[1] and keys[2] == "my-key-1"


def test_artifacts_add_takes_a_file_or_an_id_and_sends_only_the_file_id(hosted, run_script):
    responses, requests = hosted
    responses.extend([
        (201, {"data": {"fileId": FILE_ID, "kind": "output"}}),
        (200, {"data": {"fileId": OTHER_FILE_ID, "kind": "output"}}),
        (201, {"data": {"fileId": THIRD_FILE_ID, "kind": "screenshot"}}),
    ])
    result = run_script(outputs_script(f"""
        file = File(id="{FILE_ID}", filename="a", mime_type="text/plain", size_bytes=1)
        refs = [
            await ctx.artifacts.add(file),
            await ctx.artifacts.add("{OTHER_FILE_ID}"),
            await ctx.artifacts.add("{THIRD_FILE_ID}"),
        ]
        print(json.dumps([ref.model_dump(by_alias=True) for ref in refs]))
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert json.loads(result.out) == [
        {"fileId": FILE_ID, "kind": "output"},
        {"fileId": OTHER_FILE_ID, "kind": "output"},
        {"fileId": THIRD_FILE_ID, "kind": "screenshot"},
    ]
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", f"/v1/compute/runs/{RUN_ID}/artifacts")
    ] * 3
    assert [json.loads(request.content) for request in requests] == [
        {"fileId": FILE_ID},
        {"fileId": OTHER_FILE_ID},
        {"fileId": THIRD_FILE_ID},
    ]


def test_artifacts_add_refuses_a_kind(hosted, run_script):
    responses, requests = hosted
    result = run_script(outputs_script(f"""
        try:
            await ctx.artifacts.add("{FILE_ID}", kind="screenshot")
        except TypeError:
            print("type-error")
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert result.out == "type-error\n"
    assert requests == []


REFUSALS = [
    ("upload", 409, "run_not_active", "RunNotActiveError"),
    ("upload", 409, "run_files_limit_reached", "RunFilesLimitReachedError"),
    ("upload", 422, "idempotency_key_reused", "IdempotencyKeyReusedError"),
    ("add", 404, "artifact_file_not_found", "ArtifactFileNotFoundError"),
    ("add", 409, "artifact_file_expired", "ArtifactFileExpiredError"),
    ("add", 409, "run_not_active", "RunNotActiveError"),
    ("add", 403, "forbidden", "RunOutputError"),
]
CALLS = {
    "upload": 'await ctx.files.upload("a.txt", "text/plain", b"abc")',
    "add": f'await ctx.artifacts.add("{FILE_ID}")',
}


@pytest.mark.parametrize(("call", "status", "code", "error_type"), REFUSALS)
def test_api_refusals_arrive_as_typed_exceptions(
    hosted, run_script, call, status, code, error_type
):
    responses, _ = hosted
    responses.append((status, {"code": code, "message": "no way", "retryAfterSeconds": 2}))
    result = run_script(outputs_script(f"""
        try:
            {CALLS[call]}
        except RunOutputError as error:
            print(json.dumps([
                type(error).__name__, error.code, error.message, error.status_code,
                error.retry_after_seconds,
            ]))
    """), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert json.loads(result.out) == [error_type, code, "no way", status, 2]


def test_an_uncaught_refusal_ends_the_run_with_its_code_in_the_message(hosted, run_script):
    responses, _ = hosted
    responses.append((409, {"code": "run_not_active", "message": "the run is over"}))
    result = run_script(outputs_script(CALLS["add"]), extra_args=RUN_ARGS)
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "RunNotActiveError: run_not_active: the run is over"
    )


def test_a_sync_main_can_run_the_calls_in_its_own_event_loop(hosted, run_script):
    responses, requests = hosted
    responses.append((201, {"data": {"fileId": FILE_ID, "kind": "output"}}))
    result = run_script(outputs_script(
        f'print(asyncio.run(ctx.artifacts.add("{FILE_ID}")).file_id)', is_async=False
    ).replace("import io", "import asyncio\nimport io"), extra_args=RUN_ARGS)
    assert result.code == 0, result.err
    assert result.out == f"{FILE_ID}\n"
    assert len(requests) == 1


def test_outside_a_hosted_run_nothing_reaches_the_platform_even_with_cloud(
    sdk, upload_server, run_script
):
    _, requests = sdk
    result = run_script(outputs_script("""
        file = await ctx.files.upload("a.txt", "text/plain", b"abc")
        ref = await ctx.artifacts.add(file)
        print(file.id, ref.file_id)
    """), extra_args=["--cloud", "--run-id", RUN_ID])
    assert result.code == 0, result.err
    assert result.out == "local-1 local-1\n"
    assert requests == [] and upload_server.requests == []


def test_a_hosted_run_without_a_key_fails_at_the_call_not_before_main(
    hosted, monkeypatch, run_script
):
    monkeypatch.delenv("MOBILERUN_API_KEY")
    quiet = run_script(outputs_script('print("MAIN")'), extra_args=RUN_ARGS)
    assert quiet.code == 0 and quiet.out == "MAIN\n"
    result = run_script(outputs_script(CALLS["add"]), extra_args=RUN_ARGS)
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.artifacts set MOBILERUN_API_KEY"
    )


def test_a_run_id_that_is_a_dot_segment_is_refused_before_any_call(hosted, run_script):
    _, requests = hosted
    result = run_script(outputs_script(CALLS["upload"]), extra_args=["--run-id", ".."])
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.files run or file id is not a valid path segment"
    )
    assert requests == []


@pytest.mark.parametrize("flags,env", [
    ([], {}),
    (["--cloud"], {}),
    ([], {"MOBILERUN_FUNCTIONS_ENV": "cloud"}),
])
def test_local_and_cloud_resolve_the_mailbox_the_same_way(
    sdk, monkeypatch, run_script, flags, env
):
    responses, requests = sdk
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    responses.extend([(200, mailbox_response()), (200, OTP_OK)])
    result = run_script(
        source("email: Mailbox", "(await ctx.email.wait_for_otp()).code"),
        bindings={"email": MAILBOX_ID}, extra_args=flags,
    )
    assert result.code == 0, result.err
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", f"/v1/mailboxes/{MAILBOX_ID}"), ("GET", f"/v1/mailboxes/{MAILBOX_ID}/otp"),
    ]
    assert {request.headers["authorization"] for request in requests} == {"Bearer test-key"}


@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize("status", [403, 404])
def test_platform_mailbox_denied_before_main(sdk, monkeypatch, run_script, many, status):
    responses, requests = sdk
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    if many:
        responses.append((200, mailbox_response()))
    responses.append((status, {"detail": "private reason"}))
    ids = [MAILBOX_ID, OTHER_MAILBOX_ID] if many else [OTHER_MAILBOX_ID]
    selected = ids if many else OTHER_MAILBOX_ID
    field = "signup: list[Mailbox]" if many else "signup: Mailbox"
    result = run_script(source(field, 'print("MAIN")'), bindings={"signup": selected})
    assert result.code == 1
    assert result.out == ""
    reason = "not found" if status == 404 else f"API returned {status}"
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.signup {reason}"
    assert "private reason" not in result.err
    assert [r.url.path for r in requests] == [
        f"/v1/mailboxes/{ref}" for ref in ids
    ]
    assert {r.headers["authorization"] for r in requests} == {"Bearer test-key"}


@pytest.mark.parametrize("many,status", [
    (False, 200), (False, 403), (False, 503), (True, 200),
])
def test_platform_credential_denied_before_main(sdk, monkeypatch, run_script, many, status):
    responses, requests = sdk
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    if many:  # one listing serves every ref of the slot: the second ref is simply not in it
        responses.extend([(200, {"data": [credential()]}), (200, credential_by_id(credential()))])
    else:
        body = {"data": []} if status == 200 else {"detail": "unavailable"}
        responses.append((status, body))
    selected = [CREDENTIAL_ID, SECOND_CREDENTIAL_ID] if many else SECOND_CREDENTIAL_ID
    kind = "list[Credential]" if many else "Credential"
    field = f'accounts: {kind} = binding(package="com.example")'
    result = run_script(source(field, 'print("MAIN")'), bindings={"accounts": selected})
    assert result.code == 1
    assert result.out == ""
    missing = "credential not found for the declared package"
    reason = missing if status == 200 else f"API returned {status}"
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.accounts {reason}"
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
        *([id_read()] if many else []),
    ]
    assert requests[0].headers["authorization"] == "Bearer test-key"


def test_collections_are_lazy_for_local_files_and_cloud(sdk, tmp_path, run_script):
    _, requests = sdk
    result = run_script(source(
        'local: Credentials = binding(package="app")\n'
        'remote: Credentials = binding(package="app")\ninboxes: Mailboxes',
        'print("MAIN")',
    ), bindings={"local": {"file": str(tmp_path / "unused.yaml")}})
    assert result.code == 0, result.err
    assert result.out == "MAIN\n"
    assert requests == []


def test_local_device_and_mailbox_share_default_url(sdk, core, monkeypatch, run_script):
    responses, requests = sdk
    monkeypatch.delenv("MOBILERUN_BASE_URL")
    responses.append((200, mailbox_response()))
    result = run_script(
        source("device: Device\nmailbox: Mailbox", "print(ctx.mailbox.address)"),
        bindings={"mailbox": MAILBOX_ID}, extra_args=["--device-id", "dev-1"],
    )
    assert result.code == 0, result.err
    assert core.clients == []
    assert str(requests[0].url).startswith("https://api.mobilerun.ai/v1/")
    assert str(requests[0].url) == f"https://api.mobilerun.ai/v1/mailboxes/{MAILBOX_ID}"


def test_device_error_precedes_earlier_mailbox(sdk, core, run_script):
    _, requests = sdk
    result = run_script(
        source("mailbox: Mailbox\ndevice: Device", 'print("MAIN")'),
        bindings={"mailbox": MAILBOX_ID}, extra_args=["--cloud"],
    )
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.device is not available: this run has no device"
    )
    assert requests == []
    assert result.out == ""


def test_slot_error_uses_structured_reason(sdk, monkeypatch, run_script):
    from mobilerun_functions import NotAvailableError

    class DisplayError(NotAvailableError):
        def __str__(self):
            return "different display text"

    async def unavailable(self, id):
        raise DisplayError("mailbox", "resource is unavailable")

    monkeypatch.setattr(
        "mobilerun_functions._internal.bindings.BoundCollection.get", unavailable
    )
    result = run_script(
        source("signup: Mailbox", 'print("MAIN")'), bindings={"signup": MAILBOX_ID},
    )
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.signup resource is unavailable"
    )
    assert result.out == ""


@pytest.mark.parametrize("segment", ["", ".", ".."])
def test_api_path_refuses_non_resource_segments(segment):
    from mobilerun_functions import NotAvailableError
    from mobilerun_functions._internal.common import api_path

    with pytest.raises(
        NotAvailableError, match="ctx.tasks run or task id is not a valid path segment"
    ):
        api_path("/tasks/{id}", member="tasks", what="run or task id", id=segment)


def test_api_path_escapes_slashes():
    from mobilerun_functions._internal.common import api_path

    path = api_path("/tasks/{id}", member="tasks", what="run or task id", id="a/b")
    assert path == "/tasks/a%2Fb"


# credentials by id: a plain string is an id; there is no lookup by name

VAULT = 'vault: Credential = binding(package="com.example")'
CLOUD_DEVICE_ARGS = ["--cloud", "--device-id", "dev-1"]


def credential_row(credential_id, name="work", package="com.example"):
    row = credential(package, name)
    row["id"] = credential_id
    return row


def test_an_id_binding_opens_the_credential_by_id_alone(sdk, core, run_script):
    responses, requests = sdk
    responses.extend([
        (200, {"data": [credential()]}),
        (200, credential_by_id(credential())),
        (200, {"data": credential(value="id-canary")}),
    ])
    focus_device(core)
    result = run_script(source(
        f"device: Device\n{VAULT}",
        'print(ctx.vault.info.credential_name, ref(ctx.vault).id)\n'
        '    await type_credential(ctx.device, ctx.vault, "password")',
    ), bindings={"vault": CREDENTIAL_ID}, extra_args=CLOUD_DEVICE_ARGS)
    assert result.code == 0, result.err
    assert result.out == f"work {CREDENTIAL_ID}\n"
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
        id_read(),
        field_read(),
    ]
    assert "id-canary" not in result.out + result.err + json.dumps(result.envelope)


def test_a_list_slot_opens_its_ids_in_order(sdk, run_script):
    responses, requests = sdk
    responses.extend([
        (200, {"data": [
            credential_row(CREDENTIAL_ID, "work"), credential_row(SECOND_CREDENTIAL_ID, "shop"),
        ]}),
        (200, credential_by_id(credential_row(CREDENTIAL_ID, "work"))),
        (200, credential_by_id(credential_row(SECOND_CREDENTIAL_ID, "shop"))),
    ])
    result = run_script(source(
        'accounts: list[Credential] = binding(package="com.example")',
        'print([account.info.credential_name for account in ctx.accounts])',
    ), bindings={"accounts": [CREDENTIAL_ID, SECOND_CREDENTIAL_ID]}, extra_args=["--cloud"])
    assert result.code == 0, result.err
    assert result.out == "['work', 'shop']\n"
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
        id_read(),
        id_read(SECOND_CREDENTIAL_ID),
    ]


@pytest.mark.parametrize("listed", [
    [],
    [credential_row(SECOND_CREDENTIAL_ID, "work")],
], ids=["empty-listing", "another-id-listed"])
def test_an_id_the_owner_does_not_list_for_the_package_is_refused_before_main(
    sdk, run_script, listed
):
    responses, requests = sdk
    responses.append((200, {"data": listed}))
    result = run_script(
        source(VAULT, 'print("MAIN")'),
        bindings={"vault": CREDENTIAL_ID}, extra_args=["--cloud"],
    )
    assert result.code == 1
    assert result.out == ""
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.vault credential not found for the declared package"
    )
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
    ]


def test_credential_that_disappears_after_listing_has_a_detached_binding_error(sdk, run_script):
    responses, requests = sdk
    responses.extend([
        (200, {"data": [credential()]}),
        (404, {"detail": "mock-credential-error-body"}),
    ])
    result = run_script(source(
        'vault: Credentials = binding(package="com.example")',
        f"try:\n        await ctx.vault.get({CREDENTIAL_ID!r})\n"
        "    except NotAvailableError as exc:\n"
        "        assert exc.__cause__ is exc.__context__ is None\n"
        "        raise\n"
        "    else:\n"
        "        raise AssertionError('credential handle returned')",
        before="\nfrom mobilerun_functions import NotAvailableError\n",
    ))

    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.credentials credential not found for the declared package"
    )
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}), id_read(),
    ]


def test_an_id_is_matched_as_a_uuid_not_as_text(sdk, run_script):
    responses, requests = sdk
    listed = credential_row(CREDENTIAL_ID, "work")
    responses.extend([(200, {"data": [listed]}), (200, credential_by_id(listed))])
    result = run_script(
        source(VAULT, 'print(ref(ctx.vault).id)'),
        bindings={"vault": CREDENTIAL_ID.upper()}, extra_args=["--cloud"],
    )
    assert result.code == 0, result.err
    assert result.out == f"{CREDENTIAL_ID}\n"
    assert package_reads(requests)[-1] == id_read()


def test_an_id_listed_under_another_spelling_of_the_package_is_allowed(sdk, run_script):
    responses, requests = sdk
    listed = credential_row(CREDENTIAL_ID, "work", "com.example")  # the caller's spelling
    stored = credential_row(CREDENTIAL_ID, "work", "com-example")  # the id route's stored form
    responses.extend([(200, {"data": [listed]}), (200, credential_by_id(stored))])
    result = run_script(
        source(VAULT, 'print(ctx.vault.package_name)'),
        bindings={"vault": CREDENTIAL_ID}, extra_args=["--cloud"],
    )
    assert result.code == 0, result.err
    assert result.out == "com-example\n"


def test_a_local_file_credential_is_opened_by_its_package_name_id(tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text('com.example:\n  work:\n    password: "file-secret-value"\n')
    path.chmod(0o600)
    result = run_script(
        source(VAULT, 'print(ctx.vault.id, ctx.vault.info.credential_name)'),
        bindings={"vault": {"file": str(path), "account": "com.example/work"}},
    )
    assert result.code == 0, result.err
    assert result.out == "com.example/work work\n"


def test_a_local_file_id_of_another_package_is_refused(tmp_path, run_script):
    path = tmp_path / "credentials.yaml"
    path.write_text('com.other:\n  work:\n    password: "file-secret-value"\n')
    path.chmod(0o600)
    result = run_script(
        source(VAULT, 'print("MAIN")'),
        bindings={"vault": {"file": str(path), "account": "com.other/work"}},
    )
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.vault credential not found for the declared package"
    )


# round 1: ids are exact for local files, a file credential has no cloud reference, field-route
# failures are sanitized, and the slot's package gates every typing

LOCAL_TWO = 'app:\n  work:\n    password: "one"\nAPP:\n  work:\n    password: "two"\n'
LOCAL_SLOT = 'vault: Credential = binding(package="app")'


def local_file(tmp_path, text=LOCAL_TWO):
    path = tmp_path / "credentials.yaml"
    path.write_text(text)
    path.chmod(0o600)
    return path


def test_a_local_slot_opens_only_its_own_package(tmp_path, run_script):
    account, package = "app/work", "app"
    path = local_file(tmp_path)
    result = run_script(
        source(LOCAL_SLOT, 'print(ctx.vault.id, ctx.vault.package_name)'),
        bindings={"vault": {"file": str(path), "account": account}},
    )
    assert result.code == 0, result.err
    assert result.out == f"app/work {package}\n"


def test_a_local_id_of_another_case_is_refused_before_main(tmp_path, run_script):
    path = local_file(tmp_path)
    result = run_script(
        source(LOCAL_SLOT, 'print("MAIN")'),
        bindings={"vault": {"file": str(path), "account": "APP/work"}},
    )
    assert result.code == 1
    assert result.out == ""
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.vault credential not found for the declared package"
    )


def test_a_local_credential_of_another_package_is_refused_after_opening():
    listed = DictCredentials({"app": {"work": {"password": "one"}}})
    other = DictCredentials({"APP": {"work": {"password": "two"}}})
    listed.get = AsyncMock(return_value=asyncio.run(other.get("APP/work")))
    store = credential_store(listed, "app", local=True)

    async def open_it():
        return await store.get("app/work")

    with pytest.raises(NotAvailableError, match="credential not found for the declared package"):
        asyncio.run(open_it())
    listed.get.assert_awaited_once_with("app/work")


def test_a_file_credential_has_no_cloud_reference_and_no_task_request(tmp_path):
    from mobilerun_core.domains import FileCredentials, NotCloudResolvable, interface_of
    from mobilerun_core.domains import ref as core_ref

    path = local_file(tmp_path, 'app:\n  work:\n    password: "file-secret-value"\n')
    client = MagicMock()  # the recorder: any SDK request lands here
    device = spec_device()

    async def attempt():
        store = credential_store(FileCredentials(path), "app", device, local=True)
        login = await store.get("app/work")
        with pytest.raises(NotCloudResolvable):
            core_ref(login)
        assert interface_of(login).cls is Credential
        tasks = AsyncTaskManager(client)
        with pytest.raises(NotCloudResolvable):
            ref(login)
        with pytest.raises(NotCloudResolvable):
            await wait_or_stop(
                await tasks.run(
                    task="sign in", device_id=device.id, credentials=[{"id": ref(login).id}]
                )
            )

    asyncio.run(attempt())
    assert [item for item in client.mock_calls if item[0] != "with_options"] == []


def test_a_cloud_credential_ref_is_the_owners_reference(sdk):
    from mobilerun_core.domains import cloud, interface_of
    from mobilerun_core.domains import ref as core_ref

    responses, requests = sdk
    responses.extend([(200, {"data": [credential()]}), (200, credential_by_id(credential()))])

    async def open_login():
        async with cloud.CloudClient(base_url="https://api.example.test/v1") as client:
            store = credential_store(Credentials(client=client), "com.example")
            return await store.get(CREDENTIAL_ID)

    login = asyncio.run(open_login())
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
        id_read(),
    ]
    assert login.id == "work"
    assert core_ref(login) == ref(login) == ResourceRef("credential", CREDENTIAL_ID)
    assert interface_of(login).cls is Credential


TYPE_ONCE = (
    f"device: Device\n{VAULT}",
    'await type_credential(ctx.device, ctx.vault, "password")',
)
NAME_READS = [(200, {"data": [credential()]}), (200, credential_by_id(credential()))]


def foreground_device(core, package):
    observation = real_observation(local_payload(phone_state(package=package), FOCUSED_FIELD))
    core.device.observe.return_value = observation


@pytest.mark.parametrize("package", ["com.other", "COM.EXAMPLE"])
def test_the_slots_package_gates_typing_before_any_value_read(sdk, core, run_script, package):
    responses, requests = sdk
    responses.extend(NAME_READS)
    foreground_device(core, package)  # an all-apps credential would apply to this app
    result = run_script(
        source(*TYPE_ONCE), bindings={"vault": CREDENTIAL_ID}, extra_args=CLOUD_DEVICE_ARGS,
    )
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.credentials the credential's package is not in the "
        "foreground; open it first"
    )
    assert not any("/fields/" in request.url.path for request in requests)
    core.device.type_secret.assert_not_awaited()


def test_an_owner_refusal_of_the_foreground_app_types_nothing(sdk, core, run_script):
    responses, requests = sdk
    responses.extend([*NAME_READS, (409, {"code": "credential_app_mismatch"})])
    focus_device(core)
    result = run_script(
        source(*TYPE_ONCE), bindings={"vault": CREDENTIAL_ID}, extra_args=CLOUD_DEVICE_ARGS,
    )
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.credentials the credential does not apply to the foreground app"
    )
    assert package_reads(requests)[-1] == field_read()
    core.device.type_secret.assert_not_awaited()


def test_a_missing_field_after_metadata_is_a_sanitized_refusal(sdk, core, run_script):
    responses, requests = sdk
    responses.extend([*NAME_READS, (404, {"detail": "private-backend-detail"})])
    focus_device(core)
    result = run_script(
        source(*TYPE_ONCE), bindings={"vault": CREDENTIAL_ID}, extra_args=CLOUD_DEVICE_ARGS,
    )
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.credentials credential field not found for this account"
    )
    assert "private-backend-detail" not in result.out + result.err + json.dumps(result.envelope)
    assert package_reads(requests)[-1] == field_read()
    core.device.type_secret.assert_not_awaited()
    core.device.type.assert_not_awaited()


def test_a_sync_runner_called_from_a_running_loop_fails_without_io(sdk, run_script):
    responses, requests = sdk
    responses.append((200, mailbox_response()))
    inner = (
        "async def inner():\n        wait = ctx.email.wait_for_otp()\n        try:\n"
        "            asyncio.run(wait)\n        except RuntimeError as exc:\n"
        "            wait.close()\n            print('refused', exc)\n"
        "    asyncio.run(inner())"
    )
    result = run_script(
        source("email: Mailbox", inner, before="\nimport asyncio\n").replace(
            "async def main", "def main"
        ),
        bindings={"email": MAILBOX_ID},
    )
    assert result.code == 0, result.err
    assert result.out == "refused asyncio.run() cannot be called from a running event loop\n"
    assert [request.url.path for request in requests] == [f"/v1/mailboxes/{MAILBOX_ID}"]


# tasks take resources by reference

RESOURCE_TASK = (
    f"device: Device\n{VAULT}\ntasks: Tasks",
    'await wait_or_stop(await ctx.tasks.run(task="log in", device_id=ctx.device.id, '
    'credentials=[{"id": ref(ctx.vault).id}]))\n'
    '    print("RAN")',
)


def test_public_tasks_send_the_credential_as_an_id_reference_never_a_value(
    sdk, core, run_script
):
    responses, requests = sdk
    responses.extend([
        (200, {"data": [credential(value="never-sent")]}),
        (200, credential_by_id(credential())),
        (200, {"id": "task-1", "status": "queued"}),
        (200, {"status": "completed", "terminal": True, "succeeded": True}),
    ])
    result = run_script(
        source(*RESOURCE_TASK), bindings={"vault": CREDENTIAL_ID}, extra_args=CLOUD_DEVICE_ARGS,
    )
    assert result.code == 0, result.err
    assert result.out == "RAN\n"
    (post,) = [request for request in requests if request.method == "POST"]
    body = json.loads(post.content)
    assert body == {
        "task": "log in", "deviceId": "dev-1", "credentials": [{"id": CREDENTIAL_ID}],
    }
    assert "never-sent" not in post.content.decode()
    assert not any("/fields/" in request.url.path for request in requests)


TASK_DONE = [
    (200, {"id": "task-1", "status": "queued"}),
    (200, {"status": "completed", "terminal": True, "succeeded": True}),
]


def test_public_tasks_pass_core_options_through_after_the_device_check(sdk, core, run_script):
    responses, requests = sdk
    responses.extend(TASK_DONE)
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'await wait_or_stop(await ctx.tasks.run(task="tap", '
        'device_id=ctx.device.id, vision=True))\n    print("RAN")',
    ), extra_args=CLOUD_DEVICE_ARGS)
    assert result.code == 0, result.err
    (post,) = [request for request in requests if request.method == "POST"]
    assert json.loads(post.content) == {"task": "tap", "deviceId": "dev-1", "vision": True}


def test_raw_sdk_task_manager_rejects_extra_body_before_io(sdk):
    from mobilerun_core.domains.cloud import CloudClient

    _, requests = sdk
    device = spec_device()

    async def attempt():
        async with CloudClient() as client:
            tasks = bind(AsyncTaskManager(client), LoopOwner(), run_device=device)
            with pytest.raises(NotAvailableError, match="extra_body is not supported"):
                await tasks.run(
                    task="tap", device_id=device.id, extra_body={"deviceId": "another-device"}
                )

    asyncio.run(attempt())
    assert requests == []


def test_local_task_rejects_extra_body_before_io(sdk, core, run_script):
    _, requests = sdk
    result = run_script(
        tasks_script('extra_body={"deviceId": "another-device"}'), extra_args=CLOUD_DEVICE_ARGS,
    )
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.tasks extra_body is not supported"
    )
    assert requests == []


def test_public_tasks_refuse_an_unknown_option_before_any_request(sdk, core, run_script):
    responses, requests = sdk
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'await wait_or_stop(await ctx.tasks.run(task="tap", '
        'device_id=ctx.device.id, colour="red"))',
    ), extra_args=CLOUD_DEVICE_ARGS)
    assert result.code == 1
    assert "colour" in result.envelope["error"]["message"]
    assert requests == []


@pytest.mark.parametrize(("option", "name"), [
    ("vision=True", "vision"),
    ('extra_body={"deviceId": "another-device"}', "extra_body"),
])
def test_hosted_run_tasks_refuse_any_option_before_any_request(platform, run_script, option, name):
    _, requests = platform
    result = run_script(tasks_script(option), extra_args=PLATFORM_ARGS)
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        f"NotAvailableError: ctx.tasks hosted run tasks do not take task options: {name}"
    )
    assert not any("/tasks" in request.url.path for request in requests)


def test_public_tasks_refuse_a_mailbox_resource_before_any_task_request(sdk, core, run_script):
    responses, requests = sdk
    responses.append((200, mailbox_response()))
    result = run_script(source(
        "device: Device\nemail: Mailbox\ntasks: Tasks",
        'await wait_or_stop(await ctx.tasks.run(task="read mail", '
        'device_id=ctx.device.id, extensions=[ctx.email]))',
    ), bindings={"email": MAILBOX_ID}, extra_args=CLOUD_DEVICE_ARGS)
    assert result.code == 1
    assert [request.method for request in requests] == ["GET"]
    assert f"/v1/mailboxes/{MAILBOX_ID}" == requests[0].url.path


def test_hosted_run_tasks_refuse_resources_before_any_request(platform, run_script):
    responses, requests = platform
    responses.extend([
        (200, {"data": [credential()]}),
        (200, credential_by_id(credential())),
    ])
    result = run_script(
        source(*RESOURCE_TASK), bindings={"vault": CREDENTIAL_ID}, extra_args=PLATFORM_ARGS,
    )
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.tasks hosted run tasks do not take task options: credentials"
    )
    assert [request.method for request in requests] == ["GET", "GET"]
    assert not any("/tasks" in request.url.path for request in requests)


# the runner loop owns every core call and closes what it opened

@pytest.mark.parametrize("body,code", [
    ('print((await ctx.email.wait_for_otp()).code)', 0),
    ('raise RuntimeError("boom")', 1),
], ids=["success", "script-error"])
def test_the_sdk_client_is_closed_when_the_run_ends(monkeypatch, run_script, body, code):
    clients = []
    responses = deque([(200, mailbox_response()), (200, OTP_OK)])

    async def handle(request):
        status, payload = responses.popleft()
        return httpx.Response(status, json=payload)

    def client(**kwargs):
        built = SDKClient(
            **kwargs, max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )
        clients.append(built)
        return built

    monkeypatch.setattr("mobilerun_core.domains.cloud.CloudClient", client)
    monkeypatch.setenv("MOBILERUN_API_KEY", "test-key")
    monkeypatch.setenv("MOBILERUN_BASE_URL", "https://api.example.test/v1")
    result = run_script(source("email: Mailbox", body), bindings={"email": MAILBOX_ID})
    assert result.code == code
    (built,) = clients
    assert built.is_closed()


def test_two_packages_with_the_same_credential_name_round_trip_by_owner_uuid(sdk, run_script):
    responses, requests = sdk
    first = credential_row(CREDENTIAL_ID, "work", "com.example")
    second = credential_row(SECOND_CREDENTIAL_ID, "work", "com.other")
    responses.extend([
        (200, {"data": [first]}), (200, {"data": [second]}),
        (200, credential_by_id(first)), (200, credential_by_id(second)),
    ])
    result = run_script(source(
        'first: Credentials = binding(package="com.example")\n'
        'second: Credentials = binding(package="com.other")',
        'one, = [c async for c in ctx.first.list()]\n'
        '    two, = [c async for c in ctx.second.list()]\n'
        '    assert one.id == two.id == "work"\n'
        '    a = await ctx.first.get(ref(one).id)\n'
        '    b = await ctx.second.get(ref(two).id)\n'
        '    print(ref(a).id, ref(b).id)',
    ), extra_args=["--cloud"])
    assert result.code == 0, result.err
    assert result.out == f"{CREDENTIAL_ID} {SECOND_CREDENTIAL_ID}\n"
    assert package_reads(requests)[-2:] == [id_read(), id_read(SECOND_CREDENTIAL_ID)]


def test_public_task_deadline_stops_the_started_task(monkeypatch):
    import importlib

    from mobilerun_functions._internal.api.context import RunInfo
    from mobilerun_functions._internal.connection import Connection
    from mobilerun_functions._internal.run.resolution import _tasks

    monkeypatch.setattr(
        importlib.import_module("mobilerun_core.domains.tasks.wait_or_stop"),
        "TASK_POLL_INTERVAL_S", 0.01,
    )
    requests = []

    async def handle(request):
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/cancel"):
            return httpx.Response(200, json={"cancelled": True})
        if request.method == "POST":
            return httpx.Response(200, json={"id": "task-1", "status": "queued"})
        return httpx.Response(200, json={"status": "running", "terminal": False})

    async def exercise():
        async with SDKClient(
            api_key="test-key", base_url="https://api.example.test/v1", max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        ) as client:
            device = run_device()
            tasks = _tasks(client, device, RunInfo(), Connection.capture(True))
            started = await tasks.run(device_id=device.id, task="read screen")
            with pytest.raises(TimeoutError):
                await wait_or_stop(started, timeout=0.1)

    asyncio.run(exercise())
    assert requests[0] == ("POST", "/v1/tasks")
    assert requests[1:-1].count(("GET", "/v1/tasks/task-1/status")) >= 2
    assert requests[-1] == ("POST", "/v1/tasks/task-1/cancel")


def test_bound_held_credential_uses_owner_loop_and_protected_input(core):
    from mobilerun_core.domains import DictCredentials, masking_secrets, type_credential

    from mobilerun_functions._internal.bindings import bind

    focus_device(core)
    secret = Secret("synthetic")
    loops = []

    async def record_loop(*args, **kwargs):
        loops.append(asyncio.get_running_loop())

    core.device.type_secret.side_effect = record_loop

    async def exercise():
        owner = asyncio.get_running_loop()
        held = await DictCredentials({"work": secret}).get("/work")
        login = bind(held, LoopOwner(owner), package="com.example", run_device=core.device)
        await asyncio.to_thread(asyncio.run, type_credential(core.device, login, "password"))
        assert loops == [owner]
        core.device.type_secret.assert_awaited_once_with(secret, package="com.example")
        assert masking_secrets(login) == (secret,)

    asyncio.run(exercise())


@pytest.mark.parametrize("imports", ["", "from mobilerun_core.domains import type_credential"])
@pytest.mark.parametrize("denial", ["another-device", "another-foreground"])
def test_listed_credentials_keep_run_device_and_package_guards(
    sdk, core, run_script, denial, imports,
):
    responses, requests = sdk
    responses.append((200, {"data": [credential()]}))
    foreground_device(core, "com.example" if denial == "another-device" else "com.other")
    device = "object()" if denial == "another-device" else "ctx.device"
    result = run_script(source(
        'device: Device\nvault: Credentials = binding(package="com.example")',
        'login, = [c async for c in ctx.vault.list()]\n'
        f'    await type_credential({device}, login, "password")',
        before=imports,
    ), extra_args=CLOUD_DEVICE_ARGS)
    reason = ("device is not the run's device" if denial == "another-device" else
              "the credential's package is not in the foreground; open it first")
    assert result.code == 1
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.credentials {reason}"
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
    ]
    core.device.type_secret.assert_not_awaited()


def test_hosted_task_wait_failure_uses_the_sdk_exception_and_status():
    from mobilerun_sdk.sdk import WaitFailureError

    from mobilerun_functions._internal.tasks import RunTasks

    async def handle(request):
        return httpx.Response(200, json=run_task(
            "failed" if request.method == "GET" else "pending",
            succeeded=False, message="failed safely",
        ))

    async def exercise():
        async with SDKClient(
            api_key="test-key", base_url="https://api.example.test/v1", max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        ) as client:
            device = run_device()
            started = await RunTasks(client, device, "run-1").run(
                device_id=device.id, task="read screen",
            )
            with pytest.raises(WaitFailureError) as failed:
                await started.wait()
            assert isinstance(failed.value.response, TaskGetStatusResponse)
            assert failed.value.response.status == "failed"
            assert failed.value.response.message == "failed safely"
            assert started.id == "run-task-1"

    asyncio.run(exercise())


def test_a_listed_credential_uuid_is_canonicalized_before_selection(sdk, run_script):
    responses, requests = sdk
    row = credential_row(CREDENTIAL_ID.upper())
    responses.extend([(200, {"data": [row]}), (200, credential_by_id(row))])
    result = run_script(source(VAULT, 'print(ref(ctx.vault).id.lower())'),
                        bindings={"vault": CREDENTIAL_ID}, extra_args=["--cloud"])
    assert result.code == 0, result.err
    assert result.out == f"{CREDENTIAL_ID}\n"
    assert package_reads(requests)[-1] == id_read()


@pytest.mark.parametrize("public_at_start", [False, True])
@pytest.mark.parametrize("finish", ["wait", "stop"])
def test_hosted_task_id_tracks_the_public_id_while_its_route_stays_private(
    sdk, core, monkeypatch, run_script, public_at_start, finish,
):
    responses, requests = sdk
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    responses.extend([
        (202, run_task(taskId="task-public" if public_at_start else None)),
        (200, run_task("completed", taskId="task-public", succeeded=True)),
    ])
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'task = await ctx.tasks.run(task="read screen", device_id=ctx.device.id)\n'
        '    print(task.id)\n'
        f'    await task.{finish}()\n'
        '    print(task.id)',
    ), extra_args=PLATFORM_ARGS)
    assert result.code == 0, result.err
    assert result.out.splitlines() == [
        "task-public" if public_at_start else "run-task-1", "task-public",
    ]
    assert [(r.method, r.url.path) for r in requests] == [
        ("POST", "/v1/compute/runs/run-1/tasks"),
        (("GET", "/v1/compute/runs/run-1/tasks/run-task-1") if finish == "wait" else
         ("POST", "/v1/compute/runs/run-1/tasks/run-task-1/cancel")),
    ]


@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("outcome", ["normal", "error", "cancelled"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_unfinished_tasks_stop_on_run_exit_without_replacing_the_outcome(
    sdk, core, monkeypatch, run_script, capsys, hosted, outcome, cleanup_fails,
):
    responses, requests = sdk
    if hosted:
        monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    responses.append((202, run_task()) if hosted else
                     (200, {"id": "task-1", "status": "queued"}))
    body = 'task = await ctx.tasks.run(task="read screen", device_id=ctx.device.id)\n'
    if outcome == "normal":
        body += '    print("MAIN")'
    elif outcome == "error":
        body += '    raise RuntimeError("original error")'
    else:
        responses.append((200, run_task("running")) if hosted else
                         (200, {"status": "running", "terminal": False}))
        body += (
            '    asyncio.get_running_loop().call_later(0.01, asyncio.current_task().cancel)\n'
            '    await task.wait()'
        )
    if cleanup_fails:
        responses.append((500, {"code": "cleanup_failed", "message": "cleanup error"}))
    else:
        responses.append((200, run_task("cancelling")) if hosted else
                         (200, {"cancelled": True}))
    script = source("device: Device\ntasks: Tasks", body, before="\nimport asyncio\n")
    args = PLATFORM_ARGS if hosted else CLOUD_DEVICE_ARGS
    if outcome == "cancelled":
        # Direct coroutine cancellation propagates unchanged; SIGTERM has its own envelope path.
        with pytest.raises(asyncio.CancelledError):
            run_script(script, extra_args=args)
        error_text = capsys.readouterr().err
    else:
        result = run_script(script, extra_args=args)
        assert result.code == (0 if outcome == "normal" else 1), result.err
        if outcome == "error":
            assert result.envelope["error"]["message"] == "RuntimeError: original error"
        else:
            assert result.out == "MAIN\n"
        error_text = result.err
    assert "cleanup error" not in error_text
    prefix = "/v1/compute/runs/run-1/tasks/run-task-1" if hosted else "/v1/tasks/task-1"
    assert [(r.method, r.url.path) for r in requests][-1] == ("POST", prefix + "/cancel")
    assert sum(r.method == "POST" and r.url.path.endswith("/cancel") for r in requests) == 1
    assert not responses


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
@pytest.mark.parametrize("hosted", [False, True])
def test_terminal_tasks_are_not_stopped_again_at_run_exit(
    sdk, core, monkeypatch, run_script, status, hosted,
):
    responses, requests = sdk
    if hosted:
        monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    responses.extend([
        (202, run_task()) if hosted else (200, {"id": "task-1", "status": "queued"}),
        (200, run_task(status)) if hosted else (200, {"status": status, "terminal": True}),
    ])
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'await wait_or_stop(await ctx.tasks.run(task="read screen", device_id=ctx.device.id))',
    ), extra_args=PLATFORM_ARGS if hosted else CLOUD_DEVICE_ARGS)
    assert result.code == 0, result.err
    assert [r.method for r in requests] == ["POST", "GET"]
    assert not responses


def test_listed_message_metadata_has_no_io_or_get_on_another_loop(sdk, run_script):
    responses, requests = sdk
    responses.extend([(200, mailbox_response()), (200, message_page("message-1"))])
    result = run_script(source("email: Mailbox", "asyncio.run(read(ctx))", before='''
import asyncio
async def read(ctx):
    message, = [m async for m in ctx.email.messages.list()]
    print(message.id, message.info.subject)
    for value, name in [(message, "refresh"), (ctx.email.messages, "get")]:
        try:
            getattr(value, name)
        except AttributeError:
            print("metadata only")
''').replace("async def main", "def main"), bindings={"email": MAILBOX_ID})
    assert result.code == 0, result.err
    assert result.out == "message-1 code\nmetadata only\nmetadata only\n"
    assert len(requests) == 2
    assert len({r.extensions["loop"] for r in requests}) == 1


def task_record():
    return {
        "id": "task-1", "deviceId": "dev-1", "displayId": 0, "llmModel": "test-model",
        "ownerId": "org-1", "status": "completed", "task": "read screen", "terminal": True,
        "tmpDevice": False, "userId": "user-1",
    }


def test_tasks_get_and_list_forward_the_core_collection_contract(sdk, core, run_script):
    from mobilerun_sdk.types import TaskListResponse, TaskRetrieveResponse

    responses, requests = sdk
    record = task_record()
    page = {"items": [record], "pagination": {
        "hasNext": False, "hasPrev": False, "page": 1, "pages": 1, "pageSize": 20, "total": 1,
    }}
    TaskListResponse.model_validate(page)
    TaskRetrieveResponse.model_validate({"task": record})
    responses.extend([
        (200, page), (200, {"task": record}),
        (200, {"status": "completed", "terminal": True}),
    ])
    result = run_script(source("device: Device\ntasks: Tasks",
                               'listed, = [t async for t in ctx.tasks.list()]\n'
                               '    task = await ctx.tasks.get(listed.id)\n'
                               '    print(task.id, (await task.wait()).status)'),
                        extra_args=CLOUD_DEVICE_ARGS)
    assert result.code == 0, result.err
    assert result.out == "task-1 completed\n"
    assert [(r.method, r.url.path) for r in requests] == [
        ("GET", "/v1/tasks"), ("GET", "/v1/tasks/task-1"),
        ("GET", "/v1/tasks/task-1/status"),
    ]


@pytest.mark.parametrize("method", ["get", "list"])
def test_hosted_task_collection_methods_refuse_before_io(
    sdk, core, monkeypatch, run_script, method,
):
    _, requests = sdk
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    body = ('await ctx.tasks.get("task-1")' if method == "get" else
            '[task async for task in ctx.tasks.list()]')
    result = run_script(source("device: Device\ntasks: Tasks", body), extra_args=PLATFORM_ARGS)
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        f"NotAvailableError: ctx.tasks hosted run tasks do not support {method}"
    )
    assert requests == []


@pytest.mark.parametrize("hosted", [False, True])
def test_cancellation_during_task_cleanup_is_not_swallowed(hosted):
    from contextlib import AsyncExitStack

    from mobilerun_functions._internal.api.context import RunInfo
    from mobilerun_functions._internal.connection import Connection
    from mobilerun_functions._internal.run.resolution import _tasks
    from mobilerun_functions._internal.tasks import RunTasks

    requests = []

    async def handle(request):
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/cancel"):
            asyncio.get_running_loop().call_soon(asyncio.current_task().cancel)
            await asyncio.sleep(1)
            return httpx.Response(200, json=run_task("cancelling") if hosted else
                                  {"cancelled": True})
        return httpx.Response(200, json=run_task() if hosted else
                              {"id": "task-1", "status": "queued"})

    async def exercise():
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(SDKClient(
                api_key="test-key", base_url="https://api.example.test/v1", max_retries=0,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
            ))
            device = run_device()
            if hosted:
                from mobilerun_functions._internal.bindings import bind
                from mobilerun_functions._internal.common import LoopOwner

                tasks = bind(RunTasks(client, device, "run-1"), LoopOwner(),
                             run_device=device, stack=stack)
            else:
                tasks = _tasks(client, device, RunInfo(), Connection.capture(True), stack=stack)
            await tasks.run(device_id=device.id, task="read screen")

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(exercise())
    prefix = "/v1/compute/runs/run-1/tasks/run-task-1" if hosted else "/v1/tasks/task-1"
    assert requests[-1] == ("POST", prefix + "/cancel")


LOCAL_IMPORTS = "from mobilerun_functions import PhoneNumber, PhoneNumbers"
PROXY_ROW = {
    "id": "p1", "country": "US", "createdAt": "2026-01-01T00:00:00Z",
    "host": "proxy.example.test", "name": "work", "port": 8080, "status": "active",
    "type": "residential", "username": "synthetic",
}
NUMBER_ROW = {
    "id": "n1", "phoneNumber": "+12025550123", "state": "active",
    "actions": {"bindDevice": True, "cancel": True, "send": True},
    "lineCapabilities": {"sms": {"inbound": True, "outbound": True}},
    "cancellable": True, "canSend": True, "cancelAtPeriodEnd": False,
}


def domain_page(row):
    return {"items": [row], "pagination": {
        "hasNext": False, "hasPrev": False, "page": 1, "pages": 1, "pageSize": 20, "total": 1,
    }}


def test_local_account_handles_are_read_only_and_keep_owner_loop(sdk, run_script):
    from mobilerun_sdk.types.connect.proxy_retrieve_response import ProxyRetrieveResponse
    from mobilerun_sdk.types.number_retrieve_response import NumberRetrieveResponse
    from mobilerun_sdk.types.numbers.message_list_response import MessageListResponse

    responses, requests = sdk
    proxy = {**PROXY_ROW, "password": "synthetic"}
    number = {"data": NUMBER_ROW}
    messages = domain_page({
        "id": "m1", "direction": "inbound", "kind": "message", "body": "hello",
        "status": "received", "createdAt": "2026-01-02T00:00:00Z",
        "occurredAt": "2026-01-02T00:00:00Z",
    })
    ProxyRetrieveResponse.model_validate(proxy)
    NumberRetrieveResponse.model_validate(number)
    MessageListResponse.model_validate(messages)
    responses.extend([(200, proxy), (200, number), (200, messages), (200, messages)])
    before = LOCAL_IMPORTS + '''
import asyncio
async def read(ctx):
    p, n = ctx.route, ctx.line
    print(ref(p).kind, p.id, p.name, p.status)
    print(ref(n).kind, n.id, n.phone_number, n.state)
    for obj in (p, n):
        assert not any(hasattr(obj, key) for key in ("api", "info", "update", "delete", "send"))
    assert not hasattr(p, "password")
    assert not hasattr(n.messages, "delete")
    assert not hasattr(n.messages, "send")
    rows = n.messages.list(direction="inbound", since="2026-01-01T00:00:00Z")
    message, = [row async for row in rows]
    assert not hasattr(message, "refresh")
    print(message.id, message.info.body)
    assert [row.id async for row in n.messages.list()] == ["m1"]
'''
    script = source("route: Proxy\nline: PhoneNumber", "asyncio.run(read(ctx))",
                    before=before).replace("async def main", "def main")
    result = run_script(script, bindings={"route": "p1", "line": "n1"})
    assert result.code == 0, result.err
    assert result.out.splitlines() == [
        "proxy p1 work active", "phone_number n1 +12025550123 active", "m1 hello",
    ]
    assert package_reads(requests) == [
        ("GET", "/v1/connect/proxies/p1", {}),
        ("GET", "/v1/numbers/phones/n1", {}),
        ("GET", "/v1/numbers/phones/n1/messages",
         {"direction": "inbound", "since": "2026-01-01T00:00:00Z"}),
        ("GET", "/v1/numbers/phones/n1/messages", {}),
    ]
    assert len({r.extensions["loop"] for r in requests}) == 1


@pytest.mark.parametrize("kind", ["Proxies", "PhoneNumbers"])
def test_local_collections_reject_options_before_io(kind, sdk, run_script):
    _, requests = sdk
    result = run_script(source(
        f"items: {kind}", "await anext(ctx.items.list(page=2))", before=LOCAL_IMPORTS,
    ))
    assert result.code == 1
    assert result.envelope["error"]["message"] == "TypeError: list() takes no options"
    assert requests == []


@pytest.mark.parametrize(("kind", "resource_id", "payload", "path", "options"), [
    ("PhoneNumber", "n1", {"data": NUMBER_ROW}, "/v1/numbers/phones/n1",
     'direction="inbound", page=2'),
    ("Mailbox", MAILBOX_ID, mailbox_response(), f"/v1/mailboxes/{MAILBOX_ID}",
     'direction="inbound"'),
])
def test_messages_reject_options_before_listing(
    kind, resource_id, payload, path, options, sdk, run_script,
):
    responses, requests = sdk
    responses.append((200, payload))
    result = run_script(source(
        f"item: {kind}", f"await anext(ctx.item.messages.list({options}))", before=LOCAL_IMPORTS,
    ), bindings={"item": resource_id})
    assert result.code == 1
    assert result.envelope["error"]["message"] == "TypeError: unsupported message list options"
    assert package_reads(requests) == [("GET", path, {})]


def test_local_collections_only_list_and_open_existing_resources(sdk, run_script):
    from mobilerun_sdk.types.connect.proxy_list_response import ProxyListResponse
    from mobilerun_sdk.types.number_list_response import NumberListResponse

    responses, requests = sdk
    proxies, numbers = domain_page(PROXY_ROW), domain_page(NUMBER_ROW)
    ProxyListResponse.model_validate(proxies)
    NumberListResponse.model_validate(numbers)
    responses.extend([
        (200, proxies), (200, {**PROXY_ROW, "password": "synthetic"}),
        (200, numbers), (200, {"data": NUMBER_ROW}),
    ])
    result = run_script(source(
        "routes: Proxies\nlines: PhoneNumbers",
        """for store in (ctx.routes, ctx.lines):
        assert not hasattr(store, "create")
        row, = [item async for item in store.list()]
        opened = await store.get(row.id)
        assert not hasattr(row, "info") and not hasattr(opened, "info")
        print(row.kind, row.id, opened.id)""", before=LOCAL_IMPORTS,
    ))
    assert result.code == 0, result.err
    assert result.out == "proxy p1 p1\nphone_number n1 n1\n"
    assert [(r.method, r.url.path) for r in requests] == [
        ("GET", "/v1/connect/proxies"), ("GET", "/v1/connect/proxies/p1"),
        ("GET", "/v1/numbers/phones"), ("GET", "/v1/numbers/phones/n1"),
    ]


def test_hosted_phone_number_bindings(hosted, run_script):
    from mobilerun_sdk.types.number_list_response import NumberListResponse
    from mobilerun_sdk.types.number_retrieve_response import NumberRetrieveResponse
    from mobilerun_sdk.types.numbers.message_list_response import MessageListResponse

    responses, requests = hosted
    number = {"data": NUMBER_ROW}
    other_number = {"data": {**NUMBER_ROW, "id": "n2", "phoneNumber": "+12025550124"}}
    numbers = domain_page(NUMBER_ROW)
    messages = domain_page({
        "id": "m1", "direction": "inbound", "kind": "message", "body": "hello",
        "status": "received", "createdAt": "2026-01-02T00:00:00Z",
        "occurredAt": "2026-01-02T00:00:00Z",
    })
    NumberRetrieveResponse.model_validate(number)
    NumberRetrieveResponse.model_validate(other_number)
    NumberListResponse.model_validate(numbers)
    MessageListResponse.model_validate(messages)
    responses.extend([
        (200, number), (200, other_number), (200, number), (200, numbers), (200, messages),
    ])
    result = run_script(source(
        "line: PhoneNumber\npool: list[PhoneNumber]\nlines: PhoneNumbers",
        """line = ctx.line
    print(line.id, line.phone_number, line.state)
    print([item.id for item in ctx.pool])
    print([item.id async for item in ctx.lines.list()])
    message, = [row async for row in line.messages.list(direction="inbound")]
    print(message.id, message.info.body)
    assert not any(hasattr(line, key) for key in ("info", "send", "update", "delete"))
    assert not hasattr(ctx.lines, "create")""",
        before=LOCAL_IMPORTS,
    ), extra_args=RUN_ARGS, bindings={"line": "n1", "pool": ["n2", "n1"]})
    assert result.code == 0, result.err
    assert result.out.splitlines() == [
        "n1 +12025550123 active", "['n2', 'n1']", "['n1']", "m1 hello",
    ]
    assert package_reads(requests) == [
        ("GET", "/v1/numbers/phones/n1", {}),
        ("GET", "/v1/numbers/phones/n2", {}),
        ("GET", "/v1/numbers/phones/n1", {}),
        ("GET", "/v1/numbers/phones", {}),
        ("GET", "/v1/numbers/phones/n1/messages", {"direction": "inbound"}),
    ]


@pytest.mark.parametrize(("bindings", "paths", "response", "reason"), [
    ({}, [], None, "add 'line: PHONE_NUMBER_ID' to --bindings-file"),
    (
        {"line": "unknown"}, ["/v1/numbers/phones/unknown"],
        (404, {"code": "not_found", "message": "Number not found"}), "not found",
    ),
    (
        {"line": "foreign"}, ["/v1/numbers/phones/foreign"],
        (403, {"code": "forbidden", "message": "Forbidden"}), "API returned 403",
    ),
], ids=["unbound", "unknown", "foreign"])
def test_hosted_phone_number_refusal_names_slot(
    hosted, run_script, bindings, paths, response, reason,
):
    responses, requests = hosted
    if response is not None:
        responses.append(response)
    result = run_script(source(
        "line: PhoneNumber", 'print("MAIN")', before=LOCAL_IMPORTS,
    ), extra_args=RUN_ARGS, bindings=bindings)
    assert result.code == 1
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.line {reason}"
    assert result.out == ""
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", path) for path in paths
    ]


@pytest.mark.parametrize(("kind", "bindings"), [
    ("Proxy", {"email": MAILBOX_ID, "resource": "p1"}),
    ("Proxies", {"email": MAILBOX_ID}),
])
@pytest.mark.parametrize("args", [[], ["--cloud"]])
def test_hosted_local_domains_refused_before_any_io(
    kind, bindings, args, sdk, monkeypatch, run_script,
):
    responses, requests = sdk
    responses.extend([(200, mailbox_response()), (200, PROXY_ROW)])
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    result = run_script(source(
        f"email: Mailbox\nresource: {kind}", 'print("MAIN")',
    ), extra_args=args, bindings=bindings)
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.resource only available in local runs"
    )
    assert result.out == "" and requests == []


def test_device_proxy_and_account_proxy_remain_distinct(sdk, core, run_script):
    from mobilerun_core import ProxyStatus

    responses, requests = sdk
    responses.append((200, {**PROXY_ROW, "password": "synthetic"}))
    core.device.proxy_status.return_value = ProxyStatus(False, None, None)
    result = run_script(source(
        "device: Device\nroute: Proxy",
        "print(ctx.route.status, (await ctx.device.proxy_status()).connected)",
    ), bindings={"route": "p1"}, extra_args=CLOUD_DEVICE_ARGS)
    assert result.code == 0, result.err
    assert result.out == "active False\n"
    core.device.proxy_status.assert_awaited_once_with()
    assert [(r.method, r.url.path) for r in requests] == [("GET", "/v1/connect/proxies/p1")]


@pytest.mark.parametrize(("kind", "hint"), [
    ("Proxy", "PROXY_ID"), ("PhoneNumber", "PHONE_NUMBER_ID"),
])
def test_local_handle_needs_explicit_selection(kind, hint, sdk, run_script):
    _, requests = sdk
    result = run_script(source(f"item: {kind}", before=LOCAL_IMPORTS))
    assert result.code == 1
    assert result.envelope["error"]["message"] == (
        f"NotAvailableError: ctx.item add 'item: {hint}' to --bindings-file"
    )
    assert requests == []


@pytest.mark.parametrize("hosted", [True, False])
@pytest.mark.parametrize("valid", [True, False])
def test_published_task_call_waits_and_validates_output(platform, run_script, hosted, valid):
    responses, requests = platform
    fields = dict(succeeded=True, message="done", output={"answer": "yes"} if valid else {})
    if hosted:
        responses.extend([
            (202, run_task()), (200, run_task("completed", taskId="task-1", **fields)),
        ])
    else:
        responses.extend([TASK_DONE[0], (200, {"status": "completed", "terminal": True, **fields})])
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'r = await ctx.tasks.run("check", device=ctx.device, output=A, max_steps=3, timeout=5)\n'
        '    assert isinstance(r, ExecutionResult)\n'
        '    print(r.task_id, r.success, r.output and r.output.answer)',
        before="from mobilerun_functions import ExecutionResult\n"
               "class A(BaseModel):\n    answer: str",
    ), extra_args=PLATFORM_ARGS if hosted else ["--cloud", *PLATFORM_ARGS])
    assert result.code == 0, result.err
    assert result.out.strip() == ("task-1 True yes" if valid else "task-1 False None")
    assert [r.method for r in requests] == ["POST", "GET"]
    body = json.loads(requests[0].content)
    assert body["maxSteps"] == 3
    assert body.get("timeoutS") == (5 if hosted else None)


def test_published_task_call_requires_the_run_device(platform, run_script):
    _, requests = platform
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'from copy import copy\n    await ctx.tasks.run("check", device=copy(ctx.device))',
    ), extra_args=PLATFORM_ARGS)
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.tasks device is not the run's device"
    )
    assert requests == []


def test_published_type_field_keeps_package_and_device_checks(sdk, core, run_script):
    responses, requests = sdk
    responses.append((200, {"data": [credential()]}))
    foreground_device(core, "com.other")
    result = run_script(source(
        'device: Device\nvault: Credentials = binding(package="com.example")',
        'await ctx.vault.type_field(ctx.device, "password", name="work")',
    ), extra_args=CLOUD_DEVICE_ARGS)
    assert "not in the foreground" in result.envelope["error"]["message"]
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
    ]
    core.device.type_secret.assert_not_awaited()


def test_published_type_field_uses_protected_input(sdk, core, run_script, caplog):
    caplog.set_level(logging.DEBUG)
    responses, requests = sdk
    responses.extend([
        (200, {"data": [credential()]}),
        (200, {"data": credential(value="hidden-canary")}),
    ])
    focus_device(core)
    result = run_script(source(
        'device: Device\nvault: Credentials = binding(package="com.example")',
        'await ctx.vault.type_field(ctx.device, "password")',
    ), extra_args=CLOUD_DEVICE_ARGS)
    assert result.code == 0, result.err
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}), field_read(),
    ]
    core.device.type_secret.assert_awaited_once()
    core.device.type.assert_not_awaited()
    captured = caplog.text + result.err + result.out + json.dumps(result.envelope)
    assert "hidden-canary" not in captured


@pytest.mark.parametrize("selection", ["", ', name="work"'])
def test_type_field_refuses_ambiguous_metadata_before_read(sdk, core, run_script, selection):
    responses, requests = sdk
    rows = [credential_row(CREDENTIAL_ID), credential_row(SECOND_CREDENTIAL_ID)]
    responses.append((200, {"data": rows}))
    focus_device(core)
    result = run_script(source(
        'device: Device\nvault: Credentials = binding(package="com.example")',
        f'await ctx.vault.type_field(ctx.device, "password"{selection})',
    ), extra_args=CLOUD_DEVICE_ARGS)
    assert result.envelope["error"]["message"] == (
        "NotAvailableError: ctx.credentials multiple credentials match the field"
    )
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
    ]
    core.device.type_secret.assert_not_awaited()


def test_published_task_deadline_cancels_once(sdk, core, monkeypatch, run_script):
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    responses, requests = sdk
    responses.extend([
        (202, run_task()), (200, run_task("running")), (200, run_task("cancelling")),
    ])
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        'await ctx.tasks.run("check", device=ctx.device, timeout=0.1)',
    ), extra_args=PLATFORM_ARGS)
    assert result.envelope["error"]["message"].startswith("TimeoutError:")
    assert [r.method for r in requests] == ["POST", "GET", "POST"]
    assert requests[-1].url.path.endswith("/run-task-1/cancel")


@pytest.mark.parametrize("extra", ["extensions=[]", "extensions=()", "extra_body={}"])
def test_published_task_refuses_ungranted_options(platform, run_script, extra):
    _, requests = platform
    result = run_script(source(
        "device: Device\ntasks: Tasks",
        f'await ctx.tasks.run("check", device=ctx.device, {extra})',
    ), extra_args=PLATFORM_ARGS)
    assert "unexpected keyword argument" in result.envelope["error"]["message"]
    assert requests == []


def test_named_mailboxes_share_one_lookup_per_run(sdk, run_script, tmp_path):
    responses, requests = sdk
    first = mailbox_item(label="Work")
    second = mailbox_item(OTHER_MAILBOX_ID)
    responses.extend([
        (200, mailbox_page(first, has_next=True)), (200, mailbox_page(second, page=2)),
        (200, mailbox_response(second)),
        (200, mailbox_page(mailbox_item())), (200, mailbox_response()),
    ])
    config = tmp_path / "slots.yaml"
    config.write_text("other: {label: work}")
    script = source(
        'box: Mailbox = binding(label="work")\nother: Mailbox = binding(label="fallback")',
        "print(ctx.box.id, ctx.other.id)",
    )
    args = ["--cloud", "--bindings-file", str(config)]
    one = run_script(script, extra_args=args)
    two = run_script(script, extra_args=args)
    assert one.out == f"{OTHER_MAILBOX_ID} {OTHER_MAILBOX_ID}\n", one.err
    assert two.out == f"{MAILBOX_ID} {MAILBOX_ID}\n", two.err
    assert package_reads(requests) == [
        ("GET", "/v1/mailboxes", {}), ("GET", "/v1/mailboxes", {"page": "2"}),
        ("GET", f"/v1/mailboxes/{OTHER_MAILBOX_ID}", {}),
        ("GET", "/v1/mailboxes", {}), ("GET", f"/v1/mailboxes/{MAILBOX_ID}", {}),
    ]


def test_named_credentials_use_package_metadata_and_uuid(sdk, run_script):
    responses, requests = sdk
    other = credential_row(SECOND_CREDENTIAL_ID, package="com.other")
    responses.extend([
        (200, {"data": [credential(), credential_row(SECOND_CREDENTIAL_ID, "Work")]}),
        (200, credential_by_id(credential())),
        (200, {"data": [other]}), (200, credential_by_id(other)),
    ])
    result = run_script(source(
        VAULT + '\ncopy: Credential = binding(package="com.example")\n'
        'other: Credential = binding(package="com.other")',
        'print(ref(ctx.vault).id, ref(ctx.copy).id, ref(ctx.other).id)\n'
        '    print(ctx.vault._slot.listing, hasattr(ctx.vault, "list"))',
    ), bindings={key: {"name": "work"} for key in ("vault", "copy", "other")})
    assert result.code == 0, result.err
    assert result.out == f"{CREDENTIAL_ID} {CREDENTIAL_ID} {SECOND_CREDENTIAL_ID}\nNone False\n"
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}), id_read(),
        ("GET", "/v1/credentials/packages/com.other", {"values": "false"}),
        id_read(SECOND_CREDENTIAL_ID),
    ]


@pytest.mark.parametrize("rows,reason", [
    ([credential("com.example", "Work")], "not found"),
    ([credential(), credential_row(SECOND_CREDENTIAL_ID)], "multiple matches"),
])
def test_named_credential_requires_one_match(sdk, run_script, rows, reason):
    responses, requests = sdk
    responses.append((200, {"data": rows}))
    result = run_script(source(VAULT, 'print("MAIN")'), bindings={"vault": {"name": "work"}})
    assert result.out == ""
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.vault {reason}"
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}),
    ]


@pytest.mark.parametrize("status,payload,reason", [
    (403, {"detail": "body-canary"}, "API returned 403"),
    (200, credential_by_id(credential("com.other", "name-canary")), "not found"),
    (200, credential_by_id(credential(name="renamed")), "not found"),
    (200, credential_by_id(credential_row(SECOND_CREDENTIAL_ID, "name-canary")),
     "credential not found for the declared package"),
])
def test_named_credential_rechecks_open(sdk, run_script, caplog, status, payload, reason):
    caplog.set_level(logging.DEBUG)
    responses, requests = sdk
    responses.extend([(200, {"data": [credential(name="name-canary")]}), (status, payload)])
    result = run_script(source(VAULT, 'print("MAIN")'),
                        bindings={"vault": {"name": "name-canary"}})
    assert result.out == ""
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.vault {reason}"
    captured = result.err + json.dumps(result.envelope) + caplog.text
    assert "canary" not in captured
    assert CREDENTIAL_ID not in captured
    assert package_reads(requests) == [
        ("GET", "/v1/credentials/packages/com.example", {"values": "false"}), id_read(),
    ]


def test_missing_label_never_opens_the_only_mailbox(sdk, run_script):
    responses, requests = sdk
    responses.append((200, mailbox_page(mailbox_item(label="Work"))))
    result = run_script(source('box: Mailbox = binding(label="work")', 'print("MAIN")'))
    assert result.code == 1
    assert result.out == ""
    assert result.envelope["error"]["message"] == "NotAvailableError: ctx.box not found"
    assert package_reads(requests) == [("GET", "/v1/mailboxes", {})]


@pytest.mark.parametrize("second,opened,reason,paths", [
    (mailbox_page(mailbox_item(OTHER_MAILBOX_ID), page=2), mailbox_item(), "multiple matches", []),
    (mailbox_page(page=2), mailbox_item(OTHER_MAILBOX_ID), "not found",
     [f"/v1/mailboxes/{MAILBOX_ID}"]),
    (mailbox_page(page=2), mailbox_item(label="renamed"), "not found",
     [f"/v1/mailboxes/{MAILBOX_ID}"]),
])
def test_label_checks_all_pages_and_returned_id(sdk, run_script, second, opened, reason, paths):
    responses, requests = sdk
    responses.extend([
        (200, mailbox_page(mailbox_item(), has_next=True)), (200, second),
        (200, mailbox_response(opened)),
    ])
    result = run_script(source('box: Mailbox = binding(label="work")', 'print("MAIN")'))
    assert result.code == 1
    assert result.out == ""
    assert result.envelope["error"]["message"] == f"NotAvailableError: ctx.box {reason}"
    assert [r.url.path for r in requests] == ["/v1/mailboxes", "/v1/mailboxes", *paths]


@pytest.mark.parametrize("args", [[], ["--cloud"]])
@pytest.mark.parametrize("field,bindings", [
    ('box: Mailbox = binding(label="work")', None),
    ("box: Mailbox", {"box": {"label": "work"}}),
    (VAULT, {"vault": {"name": "work"}}),
])
def test_hosted_named_selection_stops_before_device(
    sdk, core, monkeypatch, run_script, args, field, bindings,
):
    _, requests = sdk
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    result = run_script(source("device: Device\n" + field, 'print("MAIN")'),
                        bindings=bindings, extra_args=[*args, "--device-id", "dev-1"])
    assert result.code == 1
    assert "requires an explicit ID" in result.err
    assert result.out == ""
    assert core.connects == []
    assert requests == []


def test_hosted_id_overrides_label(sdk, monkeypatch, run_script):
    responses, requests = sdk
    monkeypatch.setenv("MOBILERUN_FUNCTIONS_ENV", "cloud")
    responses.append((200, mailbox_response()))
    result = run_script(source('box: Mailbox = binding(label="other")', "print(ctx.box.id)"),
                        bindings={"box": MAILBOX_ID})
    assert result.out == MAILBOX_ID + "\n", result.err
    assert package_reads(requests) == [("GET", f"/v1/mailboxes/{MAILBOX_ID}", {})]


def test_named_mailbox_denied_on_later_page_closes_client(
    sdk, monkeypatch, run_script, caplog,
):
    caplog.set_level(logging.DEBUG)
    close = AsyncMock()
    monkeypatch.setattr(httpx.MockTransport, "aclose", close)
    responses, requests = sdk
    responses.extend([
        (200, mailbox_page(mailbox_item(label="label-canary"), has_next=True)),
        (403, {"detail": "body-canary"}),
    ])
    result = run_script(source("box: Mailbox", 'print("MAIN")'),
                        bindings={"box": {"label": "label-canary"}})
    assert result.out == ""
    assert result.envelope["error"]["message"] == "NotAvailableError: ctx.box API returned 403"
    captured = result.err + json.dumps(result.envelope) + caplog.text
    assert "canary" not in captured
    assert MAILBOX_ID not in captured
    assert [r.url.params.get("page") for r in requests] == [None, "2"]
    close.assert_awaited_once()
