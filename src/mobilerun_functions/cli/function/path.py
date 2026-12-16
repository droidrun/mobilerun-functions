"""Prompt for an omitted function source path."""

from pathlib import Path
from typing import Any

import click
from mobilerun.cli.base import menu, prompts  # type: ignore[import-untyped]  # Framework lacks py.typed.


def source_path(ctx: click.Context, param: click.Parameter, value: Path | None) -> Path:
    if value is not None:
        return value
    if not menu.is_interactive():
        raise click.MissingParameter(ctx=ctx, param=param)
    candidates = list(Path.cwd().glob("*.py"))
    default = str(candidates[0]) if len(candidates) == 1 else None
    while True:
        answer: Any = prompts.text_prompt("Python file", default=default)
        if not answer:
            raise click.Abort()
        path = Path(answer).expanduser()
        if path.is_file() and path.suffix == ".py":
            return path
        click.echo("Enter an existing .py file.", err=True)
