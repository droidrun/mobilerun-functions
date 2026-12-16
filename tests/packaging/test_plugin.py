from importlib.metadata import EntryPoint

import click
from mobilerun.addons.plugins import load_entry


def test_plugin_loads_all_commands():
    entry = EntryPoint(
        name="function",
        value="mobilerun_functions.cli.function.group:function",
        group="mobilerun.cli",
    )
    from mobilerun_functions.cli.function.group import PLUGIN_API_VERSION

    assert PLUGIN_API_VERSION == 1
    command = load_entry(entry)
    assert isinstance(command, click.Group)
    assert set(command.commands) == {"run", "deploy", "list", "delete"}
