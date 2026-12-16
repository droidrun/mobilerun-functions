"""Delete a deployed function with confirmation."""

from uuid import uuid4

import click
from mobilerun.cli.base import menu, prompts  # type: ignore[import-untyped]  # Mobilerun has no py.typed marker.
from mobilerun.cli.base.run import coro  # type: ignore[import-untyped]  # Mobilerun has no py.typed marker.
from mobilerun.clients.cloud.transport.client import cloud_client  # type: ignore[import-untyped]
from mobilerun.errors.cloud import CloudAuthRequired  # type: ignore[import-untyped]  # Framework lacks py.typed.
from mobilerun_sdk import AuthenticationError

from mobilerun_functions.errors import DeployError
from mobilerun_functions.function.cloud_runner import FunctionCloudRunner
from mobilerun_functions.function.deployer import FunctionDeployer


@click.command()
@click.argument("function_id", required=False)
@click.option("--yes", "-y", is_flag=True, help="Delete without prompting.")
@coro  # type: ignore[untyped-decorator]  # Mobilerun decorator is untyped.
async def delete(function_id: str | None, yes: bool) -> None:
    """Delete FUNCTION_ID from the server."""
    if function_id is None and not menu.is_interactive():
        raise click.UsageError("Missing argument 'FUNCTION_ID'.")
    if function_id is None:
        try:
            async with FunctionDeployer() as deployer:
                functions = await deployer.list()
        except (CloudAuthRequired, AuthenticationError, TypeError):
            raise click.ClickException(
                "Not logged in. Run `mobilerun account login` or set MOBILERUN_API_KEY."
            ) from None
        if not functions:
            click.echo("No scripts found.")
            return
        function_id = await prompts.select_prompt_async(
            "Select a script", [prompts.SelectChoice(item.id, item.name) for item in functions]
        )
        if function_id is None:
            raise click.Abort()
    if not yes:
        if not menu.is_interactive():
            raise click.ClickException("Refusing to delete without confirmation; pass --yes.")
        if not click.confirm(f"Delete script {function_id}?", default=False):
            return
    try:
        runner = FunctionCloudRunner()
        try:
            match = await runner.find_function(function_id)
        finally:
            await runner.aclose()
        if match is None:
            raise click.ClickException(f"Script not found: {function_id}")
        if yes or await prompts.confirm_prompt_async(
            f"Delete schedule {match.name}-schedule if present?", default=False
        ):
            async with FunctionDeployer() as deployer:
                try:
                    deleted = await deployer.delete_schedule(match.name, match.id)
                except DeployError as exc:
                    click.echo(f"Warning: {exc}", err=True)
                    deleted = None
            if deleted:
                click.echo(f"Deleted schedule {match.name}-schedule")
        client = cloud_client()
        try:
            await client.compute.functions.delete(match.id, idempotency_key=str(uuid4()))
        finally:
            await client.close()
    except (CloudAuthRequired, AuthenticationError, TypeError):
        raise click.ClickException(
            "Not logged in. Run `mobilerun account login` or set MOBILERUN_API_KEY."
        ) from None
    click.echo(f"Deleted {function_id}")
