import tomllib
from pathlib import Path


def test_dependencies_and_sources():
    data = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text())
    assert set(data["project"]["dependencies"]) == {
        "mobilerun>=1.0.0,<2",
        "mobilerun-core>=2.0.0,<3",
        "httpx>=0.27",
        "mobilerun-sdk>=6.6.0,<7",
        "pydantic>=2.11",
    }
    assert "git" not in str(data.get("tool", {}).get("uv", {}).get("sources", {}))
