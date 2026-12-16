"""List deployed functions."""

import click
from mobilerun.cli.base.run import coro  # type: ignore[import-untyped]  # Mobilerun has no py.typed marker.
from mobilerun.errors.cloud import CloudAuthRequired  # type: ignore[import-untyped]  # Framework lacks py.typed.
from mobilerun_sdk import AuthenticationError

from mobilerun_functions.function.deployer import FunctionDeployer


@click.command("list")
@click.option("--search", help="Filter functions by name.")
@coro  # type: ignore[untyped-decorator]  # Mobilerun decorator is untyped.
async def list_functions(search: str | None) -> None:
    """List deployed functions."""
    try:
        async with FunctionDeployer() as deployer:
            functions = await deployer.list(search)
    except (CloudAuthRequired, AuthenticationError, TypeError):
        raise click.ClickException(
            "Not logged in. Run `mobilerun account login` or set MOBILERUN_API_KEY."
        ) from None
    click.echo("ID\tNAME")
    for item in functions:
        click.echo(f"{item.id}\t{item.name}")
