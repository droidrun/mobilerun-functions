import asyncio
import hashlib
import importlib
from datetime import UTC, datetime
from types import SimpleNamespace as NS
from unittest.mock import ANY, AsyncMock
from uuid import UUID

import pytest

from mobilerun_functions.config import settings
from mobilerun_functions.errors import DeployError, EntryError
from mobilerun_functions.function.deployer import FunctionDeployer
from mobilerun_functions.function.entry import FunctionEntry


def response(data):
    return NS(data=data)


def function(name="hello", source="old", version=1, runtime="r5", status="ready"):
    return NS(
        id="f1",
        name=name,
        latest_version=NS(
            version=version,
            sha256=hashlib.sha256(source.encode()).hexdigest(),
            runtime_version=runtime,
            status=status,
        ),
    )


class FakeClient:
    def __init__(self):
        self.functions = NS(
            list=AsyncMock(),
            create=AsyncMock(),
            delete=AsyncMock(),
            source=AsyncMock(),
            versions=NS(create=AsyncMock(), retrieve=AsyncMock()),
        )
        self.compute = NS(functions=self.functions)
        self.routines = NS(list=AsyncMock(return_value=page([]).data), delete=AsyncMock())
        self.workflows = NS(
            flows=NS(
                retrieve_document=AsyncMock(
                    return_value=response(
                        {
                            "description": "managed-by: mobilerun-functions\nfunction-id: f1",
                            "steps": [
                                {
                                    "id": "function",
                                    "uses": "functions.run",
                                    "with": {"functionId": "f1"},
                                }
                            ],
                        }
                    )
                )
            )
        )
        self.close = AsyncMock()
        self.options = []
        self.functions.list.return_value = page([])
        self.functions.create.return_value = response(function(source="new", version=2))
        self.functions.versions.create.return_value = response(NS(version=2))
        self.functions.versions.retrieve.return_value = response(
            NS(status="ready", inspect_error=None)
        )

    def with_options(self, **kwargs):
        self.options.append(kwargs)
        return self


def page(items, has_next=False):
    return response(NS(items=items, pagination=NS(has_next=has_next)))


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text("new")
    return path


async def test_create(source):
    client = FakeClient()
    result = await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")
    assert (result.function_id, result.version_id, result.status) == ("f1", "2", "created")
    client.functions.create.assert_awaited_once_with(
        name="hello",
        source="new",
        runtime_version="r5",
        idempotency_key=ANY,
    )
    assert client.options == [{"max_retries": 0}]


async def test_unchanged_does_not_write_or_poll(source):
    client = FakeClient()
    client.functions.list.return_value = page([function(source="new")])
    result = await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")
    assert (result.status, result.version_id) == ("unchanged", "1")
    client.functions.versions.create.assert_not_awaited()
    client.functions.versions.retrieve.assert_not_awaited()
    client.functions.source.assert_not_awaited()
    assert not client.options


async def test_update(source):
    client = FakeClient()
    client.functions.list.return_value = page([function(name="hello-other"), function()])
    result = await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")
    assert (result.status, result.version_id) == ("updated", "2")
    client.functions.versions.create.assert_awaited_once_with(
        "f1", source="new", runtime_version="r5", idempotency_key=ANY
    )
    assert client.options == [{"max_retries": 0}]


async def test_unique_keys_for_same_source_different_names(source):
    client = FakeClient()
    deployer = FunctionDeployer(client)
    await deployer._deploy_source(source.read_text(), name="first")
    await deployer._deploy_source(source.read_text(), name="second")
    keys = [call.kwargs["idempotency_key"] for call in client.functions.create.await_args_list]
    assert len(set(keys)) == 2
    assert all(UUID(key).version == 4 for key in keys)


async def test_matching_pending_polls_existing_version(source):
    client = FakeClient()
    client.functions.list.return_value = page([function(source="new", status="pending_inspection")])
    result = await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")
    assert (result.status, result.version_id) == ("unchanged", "1")
    client.functions.versions.retrieve.assert_awaited_once_with(1, function_id="f1")
    client.functions.versions.create.assert_not_awaited()


@pytest.mark.parametrize("runtime,status", [("r5", "rejected"), ("r4", "ready"), (None, "ready")])
async def test_matching_rejected_or_old_runtime_uploads(source, runtime, status):
    client = FakeClient()
    client.functions.list.return_value = page(
        [function(source="new", runtime=runtime, status=status)]
    )
    result = await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")
    assert result.status == "updated"
    client.functions.versions.create.assert_awaited_once()
    client.functions.source.assert_not_awaited()


async def test_timeout_cancels_inflight_retrieve(source, monkeypatch):
    monkeypatch.setattr(settings, "READY_TIMEOUT_SECONDS", 0.01)
    client = FakeClient()

    async def slow(*args, **kwargs):
        await asyncio.sleep(10)

    client.functions.versions.retrieve.side_effect = slow
    with pytest.raises(DeployError, match="timed out"):
        await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")


async def test_waits_until_ready(source, monkeypatch):
    monkeypatch.setattr(settings, "READY_POLL_SECONDS", 0)
    client = FakeClient()
    client.functions.versions.retrieve.side_effect = [
        response(NS(status="pending_inspection")),
        response(NS(status="ready")),
    ]
    result = await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")
    assert result.status == "created"
    assert client.functions.versions.retrieve.await_count == 2
    client.functions.versions.retrieve.assert_awaited_with(2, function_id="f1")


async def test_rejected(source):
    client = FakeClient()
    client.functions.versions.retrieve.return_value = response(
        NS(status="rejected", inspect_error=NS(message="invalid code"))
    )
    result = await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")
    assert (result.status, result.error) == ("rejected", "invalid code")


async def test_timeout(source, monkeypatch):
    monkeypatch.setattr(settings, "READY_TIMEOUT_SECONDS", 0)
    client = FakeClient()
    with pytest.raises(DeployError, match="timed out"):
        await FunctionDeployer(client)._deploy_source(source.read_text(), name="hello")


async def test_list_all_pages():
    client = FakeClient()
    client.functions.list.side_effect = [page([1], True), page([2])]
    assert await FunctionDeployer(client).list("hello") == [1, 2]
    assert client.functions.list.await_args_list[0].kwargs == {"search": "hello", "page": 1}
    assert client.functions.list.await_args_list[1].kwargs == {"search": "hello", "page": 2}


async def test_injected_client_not_closed():
    client = FakeClient()
    async with FunctionDeployer(client):
        pass
    client.close.assert_not_awaited()


async def test_owned_client_closed(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(
        importlib.import_module("mobilerun_functions.function.deployer"),
        "cloud_client",
        lambda: client,
    )
    deployer = FunctionDeployer()
    await deployer.list()
    client.functions.list.assert_awaited_once()
    await deployer.aclose()
    client.close.assert_awaited_once()


async def test_deploy_app_creates_marked_functions(tmp_path):
    path = tmp_path / "app.py"
    source = (
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef first(ctx: Context): pass\n"
        "@script()\ndef second(ctx: Context): pass\n"
    )
    path.write_text(source)
    client = FakeClient()
    results = await FunctionDeployer(client).deploy_app(
        FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
    )
    assert len(results) == 2
    calls = client.functions.create.await_args_list
    assert [call.kwargs["name"] for call in calls] == ["first", "second"]
    assert calls[0].kwargs["source"] == source + '\n__mobilerun_entry__ = "first"\n'


async def test_schedule_without_device_fails_before_deploy(tmp_path):
    path = tmp_path / "app.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron\n"
        "@script(schedule=Cron('0 9 * * *'))\ndef first(ctx: Context): pass\n"
    )
    client = FakeClient()
    with pytest.raises(DeployError, match=r"schedule needs device=Device\(\.\.\.\)"):
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    client.functions.create.assert_not_awaited()


async def test_schedule_missing_required_input_fails_before_any_function_deploy(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "from pydantic import BaseModel\nclass Input(BaseModel):\n city: str\n"
        "@script()\ndef first(ctx: Context): pass\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *'))\n"
        "def second(ctx: Context, inp: Input): pass\n"
    )
    client = FakeClient()
    with pytest.raises(DeployError, match="city"):
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    client.functions.create.assert_not_awaited()


async def test_schedule_passes_input_to_flow(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "from pydantic import BaseModel\nclass Input(BaseModel):\n city: str\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *', input={'city': 'Paris'}))\n"
        "def first(ctx: Context, inp: Input): pass\n"
    )
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        billing_strategy="subscription",
                        state="ready",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    client.routines = NS(list=AsyncMock(return_value=page([]).data))
    flows = NS(
        create_from_document=AsyncMock(return_value=response(NS(flow=NS(id="r1")))),
        update=AsyncMock(),
    )
    client.workflows = NS(flows=flows)
    await FunctionDeployer(client).deploy_app(
        FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
    )
    assert flows.create_from_document.await_args.kwargs["document"]["steps"][0]["with"][
        "input"
    ] == {"city": "Paris"}
    assert flows.create_from_document.await_args.kwargs["document"]["description"] == (
        "managed-by: mobilerun-functions\nfunction-id: f1"
    )


async def test_device_marker_is_literal_and_round_trips(tmp_path):
    import ast

    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Device\n"
        "@script(device=Device(os='ios', country='DE'))\ndef first(ctx: Context): pass\n"
    )
    client = FakeClient()
    await FunctionDeployer(client).deploy_app(
        FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
    )
    source = client.functions.create.await_args.kwargs["source"]
    assignment = next(
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "__mobilerun_device__"
    )
    assert ast.literal_eval(assignment.value) == {"os": "ios", "country": "DE"}


async def test_schedule_input_is_validated_and_json_serialized(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from datetime import date\nfrom mobilerun_functions import Context, script, Cron, Device\n"
        "from pydantic import BaseModel\nclass Input(BaseModel):\n day: date\n count: int = 2\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *', input={'day': '2026-01-02'}))\n"
        "def first(ctx: Context, inp: Input): pass\n"
    )
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        billing_strategy="subscription",
                        state="ready",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    flows = NS(
        create_from_document=AsyncMock(return_value=response(NS(flow=NS(id="r1")))),
        update=AsyncMock(),
    )
    client.workflows = NS(flows=flows)
    await FunctionDeployer(client).deploy_app(
        FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
    )
    payload = flows.create_from_document.await_args.kwargs["document"]["steps"][0]["with"]["input"]
    assert payload == {"day": "2026-01-02", "count": 2}


async def test_schedule_uses_model_alias_in_wire_payload(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from pydantic import BaseModel, Field\n"
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "class Input(BaseModel):\n customer_id: int = Field(alias='customerId')\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *', input={'customerId': 42}))\n"
        "def first(ctx: Context, inp: Input): pass\n"
    )
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        billing_strategy="subscription",
                        state="ready",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    flows = NS(
        create_from_document=AsyncMock(return_value=response(NS(flow=NS(id="r1")))),
        update=AsyncMock(),
    )
    client.workflows = NS(flows=flows)
    await FunctionDeployer(client).deploy_app(
        FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
    )
    assert flows.create_from_document.await_args.kwargs["document"]["steps"][0]["with"][
        "input"
    ] == {"customerId": 42}


async def test_invalid_second_script_is_inspected_before_first_upload(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef first(ctx: Context): pass\n"
        "@script()\ndef second(ctx: Context, invalid: str): pass\n"
    )
    client = FakeClient()
    with pytest.raises(EntryError, match="BaseModel"):
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    client.functions.create.assert_not_awaited()
    client.functions.versions.create.assert_not_awaited()


async def test_unsupported_schema_is_inspected_before_first_upload(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef first(ctx: Context): pass\n"
        "@script()\ndef second(ctx: Context) -> tuple[int, str]: return (1, 'a')\n"
    )
    client = FakeClient()
    with pytest.raises(EntryError, match="prefixItems"):
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    client.functions.create.assert_not_awaited()
    client.functions.versions.create.assert_not_awaited()


async def test_delete_schedule_finds_exact_match_and_deletes():
    client = FakeClient()
    client.routines = NS(
        list=AsyncMock(return_value=page([NS(name="hello-schedule", id="r1")]).data),
        delete=AsyncMock(),
    )
    assert await FunctionDeployer(client).delete_schedule("hello", "f1") == "r1"
    client.routines.delete.assert_awaited_once_with("r1", idempotency_key=ANY)


async def test_unrelated_schedule_is_not_deleted():
    client = FakeClient()
    client.routines.list.return_value = page([NS(name="hello-schedule", id="r1")]).data
    client.workflows = NS(
        flows=NS(
            retrieve_document=AsyncMock(
                return_value=response(
                    {
                        "steps": [
                            {
                                "id": "function",
                                "uses": "functions.run",
                                "with": {"functionId": "other"},
                            }
                        ]
                    }
                )
            )
        )
    )
    with pytest.raises(DeployError, match="wasn't created for this script"):
        await FunctionDeployer(client).delete_schedule("hello", "f1")
    client.routines.delete.assert_not_awaited()


async def test_unrelated_schedule_is_not_updated_or_enabled(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *'))\n"
        "def first(ctx: Context): pass\n"
    )
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        state="ready",
                        billing_strategy="subscription",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    client.routines.list.return_value = page(
        [NS(id="r1", name="first-schedule", enabled=False)]
    ).data
    flows = NS(
        retrieve_document=AsyncMock(
            return_value=response(
                {
                    "steps": [
                        {"id": "function", "uses": "functions.run", "with": {"functionId": "other"}}
                    ]
                }
            )
        ),
        replace_document=AsyncMock(),
        update=AsyncMock(),
    )
    client.workflows = NS(flows=flows)
    result = (
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    )[0]
    assert "wasn't created for this script" in result.warning
    flows.replace_document.assert_not_awaited()
    flows.update.assert_not_awaited()


async def test_manual_schedule_with_matching_function_is_not_owned(tmp_path):
    from mobilerun_functions.function.entry import FunctionEntry

    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *'))\n"
        "def first(ctx: Context): pass\n"
    )
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        state="ready",
                        billing_strategy="subscription",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    client.routines.list.return_value = page(
        [NS(id="r1", name="first-schedule", enabled=False)]
    ).data
    document = {
        "on": {"custom": {}},
        "steps": [
            {"id": "function", "uses": "functions.run", "with": {"functionId": "f1"}},
            {"id": "manual", "uses": "custom.step", "with": {}},
        ],
    }
    flows = NS(
        retrieve_document=AsyncMock(return_value=response(document)),
        replace_document=AsyncMock(),
        update=AsyncMock(),
    )
    client.workflows = NS(flows=flows)
    client.functions.list.return_value = page([function(name="first")])
    plan = await FunctionDeployer(client).routine_plan(FunctionEntry.load_functions(path).scripts)
    assert any("left unchanged" in item for item in plan)
    result = (
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    )[0]
    assert "wasn't created for this script" in result.warning
    with pytest.raises(DeployError, match="wasn't created for this script"):
        await FunctionDeployer(client).delete_schedule("first", "f1")
    flows.replace_document.assert_not_awaited()
    flows.update.assert_not_awaited()
    client.routines.delete.assert_not_awaited()


@pytest.mark.parametrize(
    "description",
    [
        "managed-by: some-other-tool\nfunction-id: f1",
        "managed-by: mobilerun-functions\nfunction-id: another-function",
        "managed-by: mobilerun-functions\nfunction-id: f1\nextra",
    ],
)
async def test_foreign_or_modified_marker_is_never_deleted(description):
    client = FakeClient()
    client.routines.list.return_value = page([NS(name="hello-schedule", id="r1")]).data
    client.workflows.flows.retrieve_document.return_value = response(
        {
            "description": description,
            "steps": [{"id": "function", "uses": "functions.run", "with": {"functionId": "f1"}}],
        }
    )
    with pytest.raises(DeployError, match="left unchanged"):
        await FunctionDeployer(client).delete_schedule("hello", "f1")
    client.routines.delete.assert_not_awaited()


async def test_plan_lists_schedule_removal_before_deploy(tmp_path):
    from mobilerun_functions.function.entry import FunctionEntry

    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef first(ctx: Context): pass\n"
    )
    client = FakeClient()
    client.functions.list.return_value = page([function(name="first")])
    client.routines.list.return_value = page(
        [NS(name="first-schedule", id="r1", enabled=True)]
    ).data
    plan = await FunctionDeployer(client).routine_plan(FunctionEntry.load_functions(path).scripts)
    assert any("first-schedule" in line and "remove" in line for line in plan)
    client.routines.delete.assert_not_awaited()


async def test_scheduled_device_is_resolved_before_any_upload(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "@script()\ndef first(ctx: Context): pass\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *'))\ndef second(ctx: Context): pass\n"
    )
    client = FakeClient()
    client.devices = NS(list=AsyncMock(return_value=NS(items=[], pagination=NS(has_next=False))))
    from mobilerun_functions.errors import DeviceUnavailableError

    with pytest.raises(DeviceUnavailableError):
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    client.functions.create.assert_not_awaited()


async def test_removing_schedule_deletes_routine(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef first(ctx: Context): pass\n"
    )
    client = FakeClient()
    client.routines.list.return_value = page([NS(name="first-schedule", id="r1")]).data
    result = (
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    )[0]
    assert result.deleted_routine_id == "r1"
    client.routines.delete.assert_awaited_once()


async def test_unchanged_document_skips_replace_and_enables_disabled(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *'))\n"
        "def first(ctx: Context): pass\n"
    )
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        state="ready",
                        billing_strategy="subscription",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    client.routines.list.return_value = page(
        [NS(id="r1", name="first-schedule", enabled=False)]
    ).data
    document = {
        "$schema": "https://schemas.example/flow.json",
        "description": "managed-by: mobilerun-functions\nfunction-id: f1",
        "version": 1,
        "name": "first-schedule",
        "on": {"schedule": {"cron": "0 9 * * *", "timezone": "UTC"}},
        "devices": ["d1"],
        "settings": {"recording": {"mode": "off"}},
        "steps": [
            {
                "id": "function",
                "uses": "functions.run",
                "with": {"functionId": "f1", "version": "latest", "timeoutS": 600, "input": {}},
            }
        ],
    }
    flows = NS(
        retrieve_document=AsyncMock(return_value=response(document)),
        replace_document=AsyncMock(),
        update=AsyncMock(),
    )
    client.workflows = NS(flows=flows)
    await FunctionDeployer(client).deploy_app(
        FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
    )
    flows.replace_document.assert_not_awaited()
    flows.update.assert_awaited_once_with("r1", enabled=True)


async def test_duplicate_function_names_across_apps_fail_before_deploy(tmp_path):
    path = tmp_path / "app.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script(name='same')\ndef one(ctx: Context): pass\n"
        "@script(name='same')\ndef two(ctx: Context): pass\n"
    )
    client = FakeClient()
    with pytest.raises(EntryError, match="Duplicate deployed script"):
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    client.functions.create.assert_not_awaited()


async def test_schedule_create_and_redeploy_updates(tmp_path):
    path = tmp_path / "app.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *'))\n"
        "def first(ctx: Context): pass\n"
    )
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        billing_strategy="subscription",
                        state="ready",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    client.routines = NS(
        list=AsyncMock(
            side_effect=[
                page([]).data,
                page([NS(id="routine1", name="first-schedule", enabled=True)]).data,
            ]
        )
    )
    flows = NS(
        create_from_document=AsyncMock(return_value=response(NS(flow=NS(id="routine1")))),
        replace_document=AsyncMock(),
        retrieve_document=AsyncMock(
            return_value=response(
                {
                    "description": "managed-by: mobilerun-functions\nfunction-id: f1",
                    "steps": [
                        {"id": "function", "uses": "functions.run", "with": {"functionId": "f1"}}
                    ],
                }
            )
        ),
        update=AsyncMock(),
    )
    client.workflows = NS(flows=flows)
    deployer = FunctionDeployer(client)
    first = (
        await deployer.deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    )[0]
    second = (
        await deployer.deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    )[0]
    assert (first.device_id, first.routine_id, second.routine_id) == ("d1", "routine1", "routine1")
    document = flows.create_from_document.await_args.kwargs["document"]
    assert document["on"] == {"schedule": {"cron": "0 9 * * *", "timezone": "UTC"}}
    assert document["devices"] == ["d1"]
    assert document["steps"][0]["uses"] == "functions.run"
    assert document["steps"][0]["with"]["functionId"] == "f1"
    assert flows.replace_document.await_args.args == ("routine1",)
    flows.update.assert_awaited_once_with("routine1", enabled=True)


async def test_failed_schedule_enable_reports_retained_routine(tmp_path):
    path = tmp_path / "app.py"
    path.write_text(
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "@script(device=Device(), schedule=Cron('0 9 * * *'))\n"
        "def first(ctx: Context): pass\n"
    )
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        billing_strategy="subscription",
                        state="ready",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    client.routines = NS(list=AsyncMock(return_value=page([]).data))
    client.workflows = NS(
        flows=NS(
            create_from_document=AsyncMock(return_value=response(NS(flow=NS(id="routine1")))),
            update=AsyncMock(side_effect=RuntimeError("unavailable")),
        )
    )
    with pytest.raises(DeployError, match="routine1"):
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )


def webhook_source(schedule=True, state="ACTIVE"):
    timing = ", device=Device(), schedule=Cron('0 9 * * *')" if schedule else ""
    return (
        "from mobilerun_functions import Context, script, Cron, Device\n"
        "from mobilerun.models.webhooks import WebhookEndpoint\n"
        f"endpoint = WebhookEndpoint('endpoint1', 'http', None, '{state}', 'healthy', ())\n"
        f"@script(webhook=endpoint{timing})\n"
        "def first(ctx: Context): return 42\n"
    )


async def test_webhook_without_schedule_is_rejected(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(webhook_source(schedule=False))
    client = FakeClient()
    with pytest.raises(DeployError, match=r"webhook needs schedule="):
        await FunctionDeployer(client).deploy_app(
            FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
        )
    client.functions.create.assert_not_awaited()


async def test_webhook_is_final_schedule_step(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(webhook_source())
    client = FakeClient()
    client.devices = NS(
        list=AsyncMock(
            return_value=NS(
                items=[
                    NS(
                        id="d1",
                        billing_strategy="subscription",
                        state="ready",
                        created_at=datetime.now(UTC),
                    )
                ],
                pagination=NS(has_next=False),
            )
        )
    )
    client.routines = NS(list=AsyncMock(return_value=page([]).data))
    flows = NS(
        create_from_document=AsyncMock(return_value=response(NS(flow=NS(id="routine1")))),
        update=AsyncMock(),
    )
    client.workflows = NS(flows=flows)
    await FunctionDeployer(client).deploy_app(
        FunctionEntry.load_functions(path).scripts, path.read_bytes().decode("utf-8")
    )
    document = flows.create_from_document.await_args.kwargs["document"]
    assert document["steps"][1] == {
        "id": "webhook",
        "uses": "webhooks.send",
        "with": {"endpointId": "endpoint1", "data": {"result": "{{steps.function.body.result}}"}},
    }


async def test_plan_warns_inactive_and_source_clash(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(webhook_source(state="DISABLED"))
    client = FakeClient()
    client.functions.list.return_value = page([function(name="first", source="other")])
    client.functions.source.return_value = response(NS(source="other"))
    from mobilerun_functions.function.entry import FunctionEntry

    warnings = await FunctionDeployer(client).warnings(
        path.read_bytes().decode("utf-8"), FunctionEntry.load_functions(path).scripts
    )
    assert any("DISABLED" in warning for warning in warnings)
    assert any("first already exists" in warning for warning in warnings)


async def test_plan_unchanged_function_has_no_clash(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(webhook_source())
    source = (
        path.read_text()
        + '\n__mobilerun_entry__ = "first"\n'
        + "__mobilerun_device__ = {'os': 'android', 'country': None}\n"
    )
    client = FakeClient()
    client.functions.list.return_value = page([function(name="first", source=source)])
    from mobilerun_functions.function.entry import FunctionEntry

    assert (
        await FunctionDeployer(client).warnings(
            path.read_bytes().decode("utf-8"), FunctionEntry.load_functions(path).scripts
        )
        == []
    )
    client.functions.source.assert_not_awaited()


async def test_plan_changed_own_source_does_not_warn(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(webhook_source())
    client = FakeClient()
    client.functions.list.return_value = page([function(name="first", source="old")])
    client.functions.source.return_value = response(
        NS(source='old\n__mobilerun_entry__ = "first"\n')
    )
    from mobilerun_functions.function.entry import FunctionEntry

    warnings = await FunctionDeployer(client).warnings(
        path.read_bytes().decode("utf-8"), FunctionEntry.load_functions(path).scripts
    )
    assert any("first already exists" in warning for warning in warnings)


async def test_plan_clash_check_failure_does_not_block(tmp_path):
    path = tmp_path / "fn.py"
    path.write_text(webhook_source())
    client = FakeClient()
    client.functions.list.side_effect = RuntimeError("unavailable")
    from mobilerun_functions.function.entry import FunctionEntry

    assert (
        await FunctionDeployer(client).warnings(
            path.read_bytes().decode("utf-8"), FunctionEntry.load_functions(path).scripts
        )
        == []
    )


@pytest.mark.parametrize("changed", [False, True])
def test_cli_deploy_imports_once_and_rejects_changed_source(tmp_path, monkeypatch, changed):
    from click.testing import CliRunner

    from mobilerun_functions.cli.function.group import function as command

    module = importlib.import_module("mobilerun_functions.cli.function.deploy")
    prompts = importlib.import_module("mobilerun.cli.base.prompts")
    path = tmp_path / "app.py"
    counter = tmp_path / "counter"
    source = (
        "from pathlib import Path\n"
        f"p = Path({str(counter)!r})\n"
        "p.write_text(p.read_text() + 'x' if p.exists() else 'x')\n"
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef first(ctx: Context): pass\n"
    )
    path.write_text(source)
    client = FakeClient()
    monkeypatch.setattr(module, "FunctionDeployer", lambda: FunctionDeployer(client))
    monkeypatch.setattr("mobilerun.cli.base.menu.is_interactive", lambda: True)

    async def confirm(*args, **kwargs):
        if changed:
            path.write_text(source + "# changed\n")
        return True

    monkeypatch.setattr(prompts, "confirm_prompt_async", confirm)
    result = CliRunner().invoke(command, ["deploy", str(path)])
    assert counter.read_text() == "x"
    if changed:
        assert result.exit_code == 1 and "changed" in result.output
        client.functions.create.assert_not_awaited()
        client.functions.versions.create.assert_not_awaited()
    else:
        assert result.exit_code == 0, (result.output, result.exception)
        assert client.functions.create.await_args.kwargs["source"].startswith(source)


def test_cli_deploy_ignores_stale_bytecode(tmp_path, monkeypatch):
    import os
    import py_compile

    from click.testing import CliRunner

    from mobilerun_functions.cli.function.group import function as command

    path = tmp_path / "app.py"
    old = (
        "from mobilerun_functions import Context, script\n"
        "@script()\ndef stale(ctx: Context): pass\n"
    )
    source = old.replace("stale", "fresh")
    path.write_text(old)
    original = path.stat()
    py_compile.compile(str(path), doraise=True)
    path.write_text(source)
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    client = FakeClient()
    module = importlib.import_module("mobilerun_functions.cli.function.deploy")
    monkeypatch.setattr(module, "FunctionDeployer", lambda: FunctionDeployer(client))

    result = CliRunner().invoke(command, ["deploy", str(path), "--yes"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert "fresh" in result.output and "stale" not in result.output
    assert client.functions.create.await_args.kwargs["name"] == "fresh"
    assert client.functions.create.await_args.kwargs["source"].startswith(source)
