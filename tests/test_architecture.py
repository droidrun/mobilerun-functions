"""Functions reaches the cloud SDK through Core."""

import ast
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def _imports(tree):
    loaders = {"__import__", "import_module"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield node.module or ""
            if node.module in {"importlib", "builtins"}:
                for alias in node.names:
                    if alias.name in loaders and alias.asname:
                        loaders.add(alias.asname)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.attr if isinstance(node.func, ast.Attribute) else ast.unparse(node.func)
        if name not in loaders:
            continue
        args = node.args[:1] or [kw.value for kw in node.keywords if kw.arg == "name"]
        for arg in args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield arg.value


def test_sdk_imports_belong_to_core():
    for path in (ROOT / "mobilerun_functions").rglob("*.py"):
        for module in _imports(ast.parse(path.read_text())):
            assert module.partition(".")[0] != "mobilerun_sdk", (path, module)


def test_sdk_dependency_belongs_to_core():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    project = data["project"]
    groups = [
        project["dependencies"],
        *project.get("optional-dependencies", {}).values(),
        *data.get("dependency-groups", {}).values(),
        data["build-system"]["requires"],
    ]
    for group in groups:
        for entry in group:
            if isinstance(entry, str):
                assert canonicalize_name(Requirement(entry).name) != "mobilerun-sdk"
