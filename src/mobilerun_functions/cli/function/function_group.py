"""Interactive function command menu."""

import click
from mobilerun.cli.base.menu import MenuGroup  # type: ignore[import-untyped]
from mobilerun.cli.base.prompts import SelectChoice  # type: ignore[import-untyped]


class FunctionGroup(MenuGroup):  # type: ignore[misc]  # Framework MenuGroup is untyped.
    def menu_choices(self, ctx: click.Context) -> list[SelectChoice]:
        return [
            SelectChoice("run", "run", "Run a deployed function."),
            SelectChoice("deploy", "deploy", "Deploy all functions in a file."),
            SelectChoice("list", "list", "List deployed functions."),
            SelectChoice("delete", "delete", "Delete a deployed function."),
        ]
