"""Start a deployed function."""

from pathlib import Path

import click

from mobilerun_functions.cli.function.run_command import RunCommand


@click.command(cls=RunCommand)
@click.argument("target", required=False)
@click.option("--input", "input_json", help="JSON object passed to the function.")
@click.option("--input-file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--device", "device_option", help="Cloud device ID.")
@click.option("--yes", "-y", is_flag=True, help="Approve possible charges.")
def run(
    target: str | None,
    input_json: str | None,
    input_file: Path | None,
    device_option: str | None,
    yes: bool,
) -> None:
    """Run a deployed function by name or ID."""
