"""Functions reaches the cloud SDK through Core."""

import ast
import tomllib
from importlib import import_module
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_CORE_MODULES = {
    "mobilerun_core",
    "mobilerun_core.domains",
    "mobilerun_core.domains.cloud",
    "mobilerun_core.errors",
    "mobilerun_core.utils",
    "mobilerun_core.testing",
}


def _imports(tree):
    loaders = {"__import__", "import_module"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, ()
        elif isinstance(node, ast.ImportFrom):
            yield node.module or "", node.names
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
                yield arg.value, ()


def test_production_imports_use_only_public_core_modules():
    for path in (ROOT / "mobilerun_functions").rglob("*.py"):
        for module, members in _imports(ast.parse(path.read_text())):
            package = module.partition(".")[0]
            assert package != "mobilerun_sdk", (path, module)
            if package == "mobilerun_core":
                assert module in PUBLIC_CORE_MODULES, (path, module)
                for member in members:
                    assert member.name in import_module(module).__all__, (path, module, member.name)


def test_sdk_dependency_belongs_to_core():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    project = data["project"]
    groups = [
        project["dependencies"],
        *project.get("optional-dependencies", {}).values(),
        *data.get("dependency-groups", {}).values(),
        data.get("tool", {}).get("uv", {}).get("dev-dependencies", []),
        data["build-system"]["requires"],
    ]
    for group in groups:
        for entry in group:
            if isinstance(entry, str):
                assert canonicalize_name(Requirement(entry).name) != "mobilerun-sdk"
