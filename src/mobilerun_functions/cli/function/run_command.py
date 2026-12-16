"""Resolve and run a deployed function from the command line."""

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import click
from mobilerun.cli.base import menu, prompts  # type: ignore[import-untyped]
from mobilerun.errors.cloud import CloudAuthRequired  # type: ignore[import-untyped]
from mobilerun_sdk import AuthenticationError
from mobilerun_sdk.types.compute.functions.version_retrieve_response import Data as Version
from mobilerun_sdk.types.compute.serverless_function import LatestVersion

from mobilerun_functions.errors import DeviceUnavailableError, FunctionsError
from mobilerun_functions.function.cloud_runner import FunctionCloudRunner
from mobilerun_functions.function.deployer import FunctionDeployer
from mobilerun_functions.function.device_resolver import DeviceResolver


class RunCommand(click.Command):
    def invoke(self, ctx: click.Context) -> Any:
        target = ctx.params["target"]
        if target is not None and (
            target.endswith(".py") or "::" in target or Path(target).exists()
        ):
            raise click.UsageError(
                "run starts deployed scripts in the cloud; deploy first: "
                "`mobilerun function deploy FILE`"
            )
        return asyncio.run(self.select_and_run(ctx, target))

    async def select_and_run(self, ctx: click.Context, target: str | None) -> None:
        if target is None:
            if not menu.is_interactive():
                raise click.UsageError("Missing argument 'TARGET'.")
            try:
                async with FunctionDeployer() as deployer:
                    functions = await deployer.list()
            except (CloudAuthRequired, AuthenticationError, TypeError):
                raise click.ClickException(
                    "Not logged in. Run `mobilerun account login` or set MOBILERUN_API_KEY."
                ) from None
            if not functions:
                raise click.ClickException("No deployed scripts found.")
            target = await prompts.select_prompt_async(
                "Select a script", [prompts.SelectChoice(fn.id, fn.name) for fn in functions]
            )
            if target is None:
                raise click.Abort()
        await self.hosted(ctx, target)

    async def hosted(self, ctx: click.Context, target: str) -> None:
        args = ctx.params
        if args["input_json"] is not None and args["input_file"] is not None:
            raise click.UsageError("Choose either --input or --input-file.")
        if not args["yes"] and not menu.is_interactive():
            raise click.UsageError("Hosted runs may incur charges; pass --yes to approve.")
        try:
            raw = args["input_file"].read_text() if args["input_file"] else args["input_json"]
            inputs = json.loads(raw) if raw is not None else {}
            if not isinstance(inputs, dict):
                raise click.UsageError("Input JSON must be an object.")
        except (json.JSONDecodeError, UnicodeError, OSError) as exc:
            raise click.UsageError(f"Invalid input JSON or file: {exc}") from None

        try:
            runner = FunctionCloudRunner()
            try:
                function = await runner.find_function(target)
                if function is None or function.latest_ready_version is None:
                    raise click.ClickException("Script has no ready version.")
                version = function.latest_ready_version
                metadata: LatestVersion | Version
                if function.latest_version is None or function.latest_version.version != version:
                    metadata = await runner.version(function.id, version)
                else:
                    metadata = function.latest_version
                if raw is None and menu.is_interactive():
                    schema = metadata.input_schema
                    if not isinstance(schema, dict) or not isinstance(
                        schema.get("properties"), dict
                    ):
                        answer = await prompts.text_prompt_async("Input JSON", default="{}")
                        try:
                            inputs = json.loads(answer)
                        except json.JSONDecodeError as exc:
                            raise click.UsageError(f"Invalid input JSON: {exc}") from None
                        if not isinstance(inputs, dict):
                            raise click.UsageError("Input JSON must be an object.")
                    else:
                        required = schema.get("required", [])
                        if not isinstance(required, list):
                            required = []
                        properties = cast(dict[str, Any], schema["properties"])
                        for name, spec in properties.items():
                            if not isinstance(spec, dict):
                                spec = {}
                            default = spec.get("default")
                            rendered = (
                                (default if isinstance(default, str) else json.dumps(default))
                                if "default" in spec
                                else None
                            )
                            while True:
                                answer = await prompts.text_prompt_async(name, default=rendered)
                                if answer or name not in required:
                                    break
                                click.echo(f"{name} is required.", err=True)
                            if answer:
                                if spec.get("type") == "string":
                                    inputs[name] = answer
                                else:
                                    try:
                                        inputs[name] = json.loads(answer)
                                    except json.JSONDecodeError:
                                        inputs[name] = answer
                device_id = args.get("device_option")
                if not args["yes"] and not await prompts.confirm_prompt_async(
                    "Run hosted script? This may incur charges.", default=False
                ):
                    raise click.Abort()
                if metadata.requires is not None and metadata.requires.device and not device_id:
                    device_spec = await runner.device_spec(function.id, version)
                    if device_spec is None:
                        raise click.ClickException(
                            "Deployed script has no device specification; pass --device ID."
                        )
                    async with DeviceResolver() as resolver:
                        device_id = await resolver.resolve(device_spec)
                try:
                    result = await runner.run(function.id, inputs, device_id, version)
                except asyncio.CancelledError:
                    if (
                        runner.run_id
                        and menu.is_interactive()
                        and await prompts.confirm_prompt_async(
                            f"Cancel hosted run {runner.run_id}?", default=False
                        )
                    ):
                        await runner.cancel()
                    raise
                except TimeoutError:
                    raise click.ClickException(
                        f"Hosted run {runner.run_id} is still running; polling timed out."
                    ) from None
                if result.status != "done" or result.outcome != "succeeded":
                    raise click.ClickException(
                        f"Hosted run failed: {result.error_code or result.outcome or result.status}"
                    )
                click.echo(json.dumps(result.result))
            finally:
                await runner.aclose()
        except (CloudAuthRequired, AuthenticationError):
            raise click.ClickException(
                "Not logged in. Run `mobilerun account login` or set MOBILERUN_API_KEY."
            ) from None
        except ValueError as exc:
            raise click.ClickException(str(exc)) from None
        except DeviceUnavailableError as exc:
            raise click.ClickException(str(exc)) from None
        except FunctionsError as exc:
            raise click.ClickException(str(exc)) from None
