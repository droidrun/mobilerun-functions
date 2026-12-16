"""Deploy function source through the Mobilerun SDK."""

import asyncio
import hashlib
from dataclasses import asdict
from typing import Any
from uuid import uuid4

from mobilerun.clients.cloud.transport.client import cloud_client  # type: ignore[import-untyped]  # Framework lacks py.typed.
from mobilerun_sdk import AsyncMobilerun
from mobilerun_sdk.types.compute.serverless_function import ServerlessFunction
from mobilerun_sdk.types.routine_list_response import Item as RoutineItem
from pydantic import JsonValue, ValidationError

from mobilerun_functions.config import settings
from mobilerun_functions.errors import DeployError
from mobilerun_functions.function.cloud_runner import FunctionCloudRunner
from mobilerun_functions.function.device_resolver import DeviceResolver
from mobilerun_functions.function.entry import FunctionEntry
from mobilerun_functions.function.models.deployment import Deployment, DeployStatus
from mobilerun_functions.function.models.flow_document import FlowDocument
from mobilerun_functions.function.script import Script


class FunctionDeployer:
    """Push function files and wait for server inspection."""

    def __init__(self, client: AsyncMobilerun | None = None) -> None:
        self._owned = client is None
        self._client: AsyncMobilerun = client if client is not None else cloud_client()

    async def deploy_app(self, declared: list[Script], source: str) -> list[Deployment]:
        if not declared:
            raise DeployError("No scripts declared in file")
        if len({fn.name for fn in declared}) != len(declared):
            raise DeployError("Cannot deploy duplicate script names")
        if any(fn.declaration.webhook and not fn.declaration.schedule for fn in declared):
            raise DeployError(
                "webhook needs schedule=... (a .start() caller gets the output directly)"
            )
        if any(fn.declaration.schedule and fn.declaration.device is None for fn in declared):
            raise DeployError("schedule needs device=Device(...)")
        entries = [FunctionEntry.from_function(fn) for fn in declared]
        for entry in entries:
            entry.inspect()
        schedule_inputs: dict[str, dict[str, JsonValue]] = {}
        for fn, entry in zip(declared, entries, strict=True):
            schedule = fn.declaration.schedule
            if schedule is not None:
                try:
                    schedule_inputs[fn.name] = entry.input_model.model_validate(
                        dict(schedule.input)
                    ).model_dump(mode="json", by_alias=True)
                except ValidationError as exc:
                    fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors())
                    raise DeployError(
                        f"{fn.deployed_name}: invalid schedule input: {fields}"
                    ) from exc
        devices: dict[str, str] = {}
        for fn in declared:
            if fn.declaration.schedule is not None:
                assert fn.declaration.device is not None
                async with DeviceResolver(self._client) as resolver:
                    devices[fn.name] = await resolver.resolve(fn.declaration.device)
        results = []
        for fn in declared:
            marked = self._marked_source(source, fn)
            result = await self._deploy_source(marked, name=fn.deployed_name)
            schedule = fn.declaration.schedule
            if schedule is not None and result.status != "rejected":
                device_id = devices[fn.name]
                result.device_id = device_id
                name = f"{fn.deployed_name}-schedule"
                routine = await self._find_schedule(fn.deployed_name)
                # Playground cloudpush.py build_document: the document API resolves
                # functions.run to the action ID required by routines.create/update.
                document: FlowDocument = {
                    "version": 1,
                    "name": name,
                    # flow-document.schema.ts:163-171 and canonicalDocument:300-309.
                    "description": (
                        f"managed-by: mobilerun-functions\nfunction-id: {result.function_id}"
                    ),
                    "on": {
                        "schedule": {"cron": schedule.expression, "timezone": schedule.timezone}
                    },
                    "devices": [device_id],
                    "settings": {"recording": {"mode": "off"}},
                    "steps": [
                        {
                            "id": "function",
                            "name": fn.deployed_name,
                            "uses": "functions.run",
                            "with": {
                                "functionId": result.function_id,
                                "version": "latest",
                                "timeoutS": 600,
                                "input": schedule_inputs[fn.name],
                            },
                        }
                    ],
                }
                if fn.declaration.webhook is not None:
                    # Append a final emit step so successful scheduled outputs
                    # are sent to the configured webhook endpoint.
                    document["steps"].append(
                        {
                            "id": "webhook",
                            "uses": "webhooks.send",
                            "with": {
                                "endpointId": fn.declaration.webhook.id,
                                "data": {"result": "{{steps.function.body.result}}"},
                            },
                        }
                    )
                flows = self._client.with_options(max_retries=0).workflows.flows
                if routine is not None:
                    result.routine_id = routine.id
                    # The SDK retrieve_document endpoint returns the canonical document.
                    stored = (await flows.retrieve_document(result.routine_id)).data
                    if not self._owned_schedule(stored, result.function_id):
                        result.warning = (
                            f"routine {name} exists but wasn't created for this script; "
                            "left unchanged"
                        )
                        result.routine_id = None
                        results.append(result)
                        continue
                    if self._managed_schedule(stored) != self._managed_schedule(document):
                        await flows.replace_document(
                            result.routine_id, document=document, idempotency_key=str(uuid4())
                        )
                    if not routine.enabled:
                        await flows.update(result.routine_id, enabled=True)
                else:
                    created = await flows.create_from_document(
                        document=document, idempotency_key=str(uuid4())
                    )
                    result.routine_id = created.data.flow.id
                    try:
                        await flows.update(result.routine_id, enabled=True)
                    except Exception as exc:
                        raise DeployError(
                            f"Routine {result.routine_id} was created but could not be enabled"
                        ) from exc
            elif schedule is None and result.status != "rejected":
                try:
                    result.deleted_routine_id = await self.delete_schedule(
                        fn.deployed_name, result.function_id
                    )
                except DeployError as exc:
                    result.warning = str(exc)
            results.append(result)
        return results

    async def _find_schedule(self, name: str) -> RoutineItem | None:
        routine_name = f"{name}-schedule"
        matches: list[RoutineItem] = []
        page = 1
        while True:
            data = await self._client.routines.list(search=routine_name, page=page)
            matches.extend(item for item in data.items if item.name == routine_name)
            if not data.pagination.has_next:
                break
            page += 1
        if len(matches) > 1:
            raise DeployError(f"Multiple routines named {routine_name}")
        return matches[0] if matches else None

    @staticmethod
    def _managed_schedule(document: object) -> tuple[object, object, object]:
        if not isinstance(document, dict):
            return None, None, None
        on = document.get("on")
        schedule = on.get("schedule") if isinstance(on, dict) else None
        steps = document.get("steps")
        managed_steps = (
            [(step.get("uses"), step.get("with")) for step in steps if isinstance(step, dict)]
            if isinstance(steps, list)
            else None
        )
        return schedule, document.get("devices"), managed_steps

    @staticmethod
    def _marked_source(source: str, fn: Script) -> str:
        marked = source + "\n" + f'{settings.ENTRY_MARKER} = "{fn.name}"\n'
        if fn.declaration.device is not None:
            marked += f"{settings.DEVICE_MARKER} = {asdict(fn.declaration.device)!r}\n"
        return marked

    @staticmethod
    def _owned_schedule(document: object, function_id: str) -> bool:
        if not isinstance(document, dict) or not isinstance(document.get("steps"), list):
            return False
        if document.get("description") != (
            f"managed-by: mobilerun-functions\nfunction-id: {function_id}"
        ):
            return False
        return any(
            isinstance(step, dict)
            and step.get("id") == "function"
            and step.get("uses") == "functions.run"
            and isinstance(step.get("with"), dict)
            and step["with"].get("functionId") == function_id
            for step in document["steps"]
        )

    async def delete_schedule(self, name: str, function_id: str) -> str | None:
        routine = await self._find_schedule(name)
        if routine is None:
            return None
        document = (await self._client.workflows.flows.retrieve_document(routine.id)).data
        if not self._owned_schedule(document, function_id):
            raise DeployError(
                f"routine {name}-schedule exists but wasn't created for this script; left unchanged"
            )
        await self._client.with_options(max_retries=0).routines.delete(
            routine.id, idempotency_key=str(uuid4())
        )
        return str(routine.id)

    async def warnings(self, source: str, declared: list[Script]) -> list[str]:
        warnings = []
        for fn in declared:
            webhook = fn.declaration.webhook
            if webhook is not None and webhook.state != "ACTIVE":
                warnings.append(f"{fn.deployed_name}: webhook {webhook.id} is {webhook.state}")
            marked = self._marked_source(source, fn)
            try:
                existing = await FunctionCloudRunner(self._client).find_function(fn.deployed_name)
                if existing is None or existing.latest_version is None:
                    continue
                latest = existing.latest_version
                if latest.sha256 == hashlib.sha256(marked.encode("utf-8")).hexdigest():
                    continue
                warnings.append(
                    f"{fn.deployed_name} already exists (ownership cannot be verified)"
                    " — will be updated"
                )
            except Exception:
                # Clash detection is advisory and must not prevent deployment.
                continue
        return warnings

    async def routine_plan(self, declared: list[Script]) -> list[str]:
        plan = []
        for fn in declared:
            routine = await self._find_schedule(fn.deployed_name)
            name = f"{fn.deployed_name}-schedule"
            if routine is None:
                if fn.declaration.schedule is not None:
                    plan.append(f"routine {name}: create and enable")
                continue
            existing = await FunctionCloudRunner(self._client).find_function(fn.deployed_name)
            document = (await self._client.workflows.flows.retrieve_document(routine.id)).data
            if existing is None or not self._owned_schedule(document, existing.id):
                plan.append(
                    f"routine {name} exists but wasn't created for this script; left unchanged"
                )
            elif fn.declaration.schedule is None:
                plan.append(f"routine {name}: remove")
            else:
                plan.append(
                    f"routine {name}: update if changed"
                    + (" and enable" if not routine.enabled else "")
                )
        return plan

    async def _deploy_source(self, source: str, *, name: str) -> Deployment:
        sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
        functions = self._client.compute.functions
        existing = await FunctionCloudRunner(self._client).find_function(name)
        status: DeployStatus
        if existing is None:
            created = await self._client.with_options(max_retries=0).compute.functions.create(
                name=name,
                source=source,
                runtime_version=settings.RUNTIME_VERSION,
                idempotency_key=str(uuid4()),
            )
            function_id = created.data.id
            if created.data.latest_version is None:
                raise DeployError("Created script has no latest version")
            version = created.data.latest_version.version
            status = "created"
        else:
            function_id = existing.id
            if existing.latest_version is None:
                raise DeployError("Script has no latest version")
            version = existing.latest_version.version
            latest = existing.latest_version
            if (
                latest.sha256 == sha
                and latest.runtime_version == settings.RUNTIME_VERSION
                and latest.status != "rejected"
            ):
                status = "unchanged"
                if latest.status == "ready":
                    return Deployment(
                        function_id=function_id, version_id=str(version), status=status
                    )
            else:
                created_version = await self._client.with_options(
                    max_retries=0
                ).compute.functions.versions.create(
                    function_id,
                    source=source,
                    runtime_version=settings.RUNTIME_VERSION,
                    idempotency_key=str(uuid4()),
                )
                version = created_version.data.version
                status = "updated"

        try:
            if settings.READY_TIMEOUT_SECONDS <= 0:
                raise TimeoutError
            async with asyncio.timeout(settings.READY_TIMEOUT_SECONDS):
                while True:
                    result = (
                        await functions.versions.retrieve(version, function_id=function_id)
                    ).data
                    if result.status == "ready":
                        return Deployment(
                            function_id=function_id, version_id=str(version), status=status
                        )
                    if result.status == "rejected":
                        error = result.inspect_error.message if result.inspect_error else None
                        return Deployment(
                            function_id=function_id,
                            version_id=str(version),
                            status="rejected",
                            error=error,
                        )
                    await asyncio.sleep(settings.READY_POLL_SECONDS)
        except TimeoutError as exc:
            raise DeployError(
                f"Script {function_id} version {version} inspection timed out"
            ) from exc

    async def list(self, search: str | None = None) -> list[ServerlessFunction]:
        items: list[ServerlessFunction] = []
        page = 1
        while True:
            kwargs: dict[str, Any] = {"page": page}
            if search is not None:
                kwargs["search"] = search
            data = (await self._client.compute.functions.list(**kwargs)).data
            items.extend(data.items)
            if not data.pagination.has_next:
                return items
            page += 1

    async def aclose(self) -> None:
        if self._owned:
            await self._client.close()

    async def __aenter__(self) -> "FunctionDeployer":
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()
