"""Load a script file and find its entry point."""

from __future__ import annotations

import ast
import sys
import types
from pathlib import Path

from ._constants import MODULE_NAME
from .bindings import Credentials, binding
from .entry import EntryPoint, take
from .errors import EntryPointError, NoEntryPointError


class ScriptImportError(Exception):
    """Executing the script module failed (syntax error, any exception or exit at import)."""

    def __init__(self, exc: BaseException) -> None:
        super().__init__(f"{type(exc).__name__}: {exc}")
        self.original = exc


class ScriptSyntaxError(ScriptImportError):
    """The script does not compile (`original` is the `SyntaxError` or `ValueError`)."""


def load_script(path: str | Path) -> EntryPoint:
    """Execute the script module and return its entry point.

    Raises `OSError` when the file cannot be read, `ScriptImportError` when compiling or executing
    it fails (`ScriptSyntaxError` for the former) and `EntryPointError` for a missing or invalid
    entry point.
    """
    source = Path(path).read_bytes()
    take(MODULE_NAME)
    sys.modules.pop(MODULE_NAME, None)
    try:
        tree = ast.parse(source, str(path))
        code = compile(tree, str(path), "exec")
    except (SyntaxError, ValueError) as exc:
        raise ScriptSyntaxError(exc) from exc
    module = types.ModuleType(MODULE_NAME)
    module.__file__ = str(path)
    sys.modules[MODULE_NAME] = module
    try:
        exec(code, module.__dict__)  # noqa: S102 - running the script is the point
    except EntryPointError:
        raise
    except TypeError as exc:
        # A removed keyword fails during class creation, before we have an entry point.
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            target = node.func
            if not isinstance(target, ast.Name):
                continue
            old_label = module.__dict__.get(target.id) is binding and any(
                keyword.arg == "label" for keyword in node.keywords
            )
            if old_label:
                error = EntryPointError("binding(label=...) was removed")
                error.hint = "Declare a Mailbox and supply its id in --bindings-file."
                raise error from None
        raise ScriptImportError(exc) from exc
    except (Exception, SystemExit) as exc:
        raise ScriptImportError(exc) from exc
    entry = take(MODULE_NAME)
    if entry is None:
        raise NoEntryPointError()
    if entry.bindings:
        _check_slots(tree, entry)
    return entry


def _check_slots(tree: ast.Module, entry: EntryPoint) -> None:
    """Catch repeated annotations lost by Python and direct 0.2 collection calls."""
    slots = {item.name for item in entry.bindings if item.slot}
    stores = {item.name for item in entry.bindings if item.interface is Credentials}
    classes = {cls.__name__ for cls in entry.context_model.__mro__}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name in classes:
            seen = set()
            for field in node.body:
                if not isinstance(field, ast.AnnAssign) or not isinstance(field.target, ast.Name):
                    continue
                name = field.target.id
                if name in slots and name in seen:
                    raise EntryPointError(f"{name}: duplicate slot name")
                seen.add(name)
        if not isinstance(node, ast.Attribute) or node.attr != "type_field":
            continue
        receiver = node.value
        direct_call = (
            isinstance(receiver, ast.Attribute)
            and receiver.attr in stores
            and isinstance(receiver.value, ast.Name)
            and receiver.value.id == entry.func.__code__.co_varnames[1]
        )
        if direct_call:
            error = EntryPointError("Credentials.type_field was removed")
            error.hint = "Declare a Credential or call await store.get(name) before type_field."
            raise error
