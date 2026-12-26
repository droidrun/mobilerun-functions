"""The README agrees with the code."""

import ast
import json
import re
import sys
from pathlib import Path

from mobilerun_functions import (
    RESERVED_ERROR_CODES,
)
from mobilerun_functions._internal.script.check import INSPECT_ERROR_CODES

ROOT = Path(__file__).parent.parent
README = (ROOT / "README.md").read_text()


def _marked(name: str) -> str:
    match = re.search(rf"<!-- {name}:start -->(.*?)<!-- {name}:end -->", README, re.S)
    assert match, f"README has no {name} block"
    return match.group(1)


def test_readme_lists_exactly_the_reserved_codes():
    assert set(re.findall(r"`([a-z_]+)`", _marked("reserved-codes"))) == set(RESERVED_ERROR_CODES)


def test_readme_lists_exactly_the_inspect_codes():
    block = _marked("inspect-codes")
    assert set(re.findall(r"^- `([a-z_]+)`", block, re.M)) == set(INSPECT_ERROR_CODES)


def test_the_script_format_example_is_a_valid_script(tmp_path, capsys):
    from mobilerun_functions._internal import cli

    section = README.split("## Hello")[1].split("## Test a script")[0]
    example = re.search(r"```python\n(.*?)```", section, re.S)
    assert example
    path = tmp_path / "format.py"
    path.write_text(example.group(1))
    assert cli.main(["inspect", str(path)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["warnings"] == [] and doc["outputKind"] == "value"


def test_the_readme_sample_is_a_valid_script(tmp_path, capsys):
    from mobilerun_functions._internal import cli

    section = README.split("### Dataset example")[1].split("## Context reference")[0]
    sample = re.search(r"```python\n(.*?)```", section, re.S)
    assert sample
    path = tmp_path / "sample.py"
    path.write_text(sample.group(1))
    assert cli.main(["inspect", str(path)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["datasetKey"] == "sku" and doc["async"] is True
    assert doc["inputSchema"]["properties"]["since"]["format"] == "date"
    assert set(doc["outputSchema"]["properties"]["items"]["items"]["properties"]) == {
        "sku",
        "name",
        "unitPrice",
    }


def test_readme_local_agent_sample_inspects_without_agent_packages(tmp_path, capsys, monkeypatch):
    from mobilerun_functions._internal import cli

    section = README.split("### Run agent steps with your own agent")[1]
    sample = re.search(r"```python\n(.*?)```", section.split("## Commands reference")[0], re.S)
    assert sample
    path = tmp_path / "check_login.py"
    path.write_text(sample.group(1))
    monkeypatch.setitem(sys.modules, "mobilerun", None)
    monkeypatch.setitem(sys.modules, "mobilerun_agents", None)

    assert cli.main(["inspect", str(path)]) == 0
    requires = json.loads(capsys.readouterr().out)["requires"]
    assert requires["tasks"] is True
    assert requires["device"] is True


def test_readme_section_order():
    headings = re.findall(r"^## (.+)$", README, re.M)
    assert headings == [
        "Install",
        "Examples",
        "Hello",
        "Test a script",
        "State between runs",
        "Datasets",
        "Context reference",
        "Commands reference",
        "Platform contract",
        "Development",
    ]


def test_readme_state_example_runs_twice(run_script):
    section = README.split("## State between runs")[1].split("## Datasets")[0]
    source = re.search(r"```python\n(.*?)```", section, re.S).group(1)
    first = run_script(source, state=None)
    second = run_script(source, state=first.envelope["state"])
    assert first.envelope["result"] == {"count": 1}
    assert second.envelope["result"] == {"count": 2}



def test_readme_and_examples_use_only_public_import_paths():
    samples = re.findall(r"```python\n(.*?)```", README, re.S)
    samples.extend(path.read_text() for path in (ROOT / "examples").rglob("*.py"))
    for sample in samples:
        for node in ast.walk(ast.parse(sample)):
            if isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            for module in modules:
                if module.startswith("mobilerun_functions"):
                    assert module in {"mobilerun_functions", "mobilerun_functions.testing"}
