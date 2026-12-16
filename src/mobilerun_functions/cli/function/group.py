"""Script command group and plugin entry point."""

import click

from .delete import delete
from .deploy import deploy
from .function_group import FunctionGroup
from .list import list_functions
from .run import run

PLUGIN_API_VERSION = 1


@click.group(cls=FunctionGroup)
def function() -> None:
    """Deploy and run Mobilerun functions."""


function.add_command(run)
function.add_command(deploy)
function.add_command(list_functions)
function.add_command(delete)
