"""Deploy all declared functions in a file."""

from pathlib import Path

import click
from mobilerun.cli.base import menu, prompts  # type: ignore[import-untyped]
from mobilerun.cli.base.run import coro  # type: ignore[import-untyped]
from mobilerun.errors.cloud import CloudAuthRequired  # type: ignore[import-untyped]
from mobilerun_sdk import AuthenticationError

from mobilerun_functions.cli.function.path import source_path
from mobilerun_functions.errors import DeployError, DeviceUnavailableError, EntryError
from mobilerun_functions.function.deployer import FunctionDeployer
from mobilerun_functions.function.entry import FunctionEntry


@click.command()
@click.argument(
    "path",
    required=False,
    callback=source_path,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option("--yes", "-y", is_flag=True, help="Confirm possible charges without prompting.")
@coro  # type: ignore[untyped-decorator]
async def deploy(path: Path, yes: bool) -> None:
    """Deploy every function declared in FILE; phones may incur charges."""
    try:
        source = path.read_bytes()
        functions = FunctionEntry.load_functions(path, source=source).scripts
        if path.read_bytes() != source:
            raise DeployError("Source file changed during inspection; nothing deployed. Retry.")
        for fn in functions:
            FunctionEntry.from_function(fn).inspect()
        click.echo("Deployment plan:")
        for fn in functions:
            schedule = fn.declaration.schedule
            timing = f"{schedule.expression} ({schedule.timezone})" if schedule else "none"
            phone = "existing phone required" if fn.declaration.device else "no phone"
            click.echo(f"{fn.deployed_name}\tschedule: {timing}\t{phone}")
        async with FunctionDeployer() as deployer:
            for warning in await deployer.warnings(source.decode("utf-8"), functions):
                click.echo(f"Warning: {warning}")
            for action in await deployer.routine_plan(functions):
                click.echo(action)
            if not yes:
                if not menu.is_interactive():
                    raise click.UsageError("Refusing to deploy without confirmation; pass --yes.")
                if not await prompts.confirm_prompt_async(
                    "Deploy functions? This may incur charges.", default=False
                ):
                    raise click.Abort()
            if path.read_bytes() != source:
                raise DeployError(
                    "Source file changed since the deployment plan; nothing deployed. Retry."
                )
            results = await deployer.deploy_app(functions, source.decode("utf-8"))
        click.echo("FUNCTION\tSTATUS\tDEVICE\tROUTINE")
        for fn, result in zip(functions, results, strict=True):
            click.echo(
                f"{fn.deployed_name}\t{result.status}\t"
                f"{result.device_id or '-'}\t{result.routine_id or '-'}"
            )
            if result.error:
                click.echo(result.error, err=True)
            if result.warning:
                click.echo(f"Warning: {result.warning}", err=True)
        if any(result.status == "rejected" for result in results):
            raise click.exceptions.Exit(1)
    except (CloudAuthRequired, AuthenticationError, TypeError):
        raise click.ClickException(
            "Not logged in. Run `mobilerun account login` or set MOBILERUN_API_KEY."
        ) from None
    except (DeployError, DeviceUnavailableError, EntryError) as exc:
        raise click.ClickException(str(exc)) from None
    except (OSError, UnicodeError) as exc:
        raise click.ClickException(
            f"Cannot read deployment source; nothing deployed: {exc}"
        ) from None
