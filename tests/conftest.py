from __future__ import annotations

import json
import textwrap
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from native_core import FOCUSED_FIELD, CloudPhone, phone_state, ui_payload

from mobilerun_functions._internal.runtime import cli
from mobilerun_functions._internal.runtime.script.entry import _ENTRY_POINTS


@pytest.fixture(autouse=True)
def clean_registry():
    _ENTRY_POINTS.clear()
    yield
    _ENTRY_POINTS.clear()


@pytest.fixture
def write_script(tmp_path: Path) -> Callable[[str], Path]:
    def _write(source: str) -> Path:
        path = tmp_path / "script.py"
        path.write_text(textwrap.dedent(source))
        return path

    return _write


@dataclass
class RunResult:
    code: int
    envelope: dict[str, Any] | None
    out: str
    err: str


@pytest.fixture
def run_script(tmp_path: Path, write_script, capsys) -> Callable[..., RunResult]:
    def _run(
        source: str,
        input_data: Any = None,
        *,
        raw_input: str | None = None,
        state: Any = ...,
        extra_args: list[str] | None = None,
        bindings: dict[str, Any] | None = None,
    ) -> RunResult:
        script_path = write_script(source)
        input_file = tmp_path / "in.json"
        input_file.write_text(raw_input if raw_input is not None else json.dumps(input_data or {}))
        result_file = tmp_path / "out.json"
        result_file.unlink(missing_ok=True)
        argv = [
            "run",
            str(script_path),
            "--input-file",
            str(input_file),
            "--result-file",
            str(result_file),
        ]
        if state is not ...:
            state_file = tmp_path / "state.json"
            state_file.write_text(json.dumps(state))
            argv += ["--state-file", str(state_file)]
        if bindings is not None:
            bindings_path = tmp_path / "bindings.json"
            bindings_path.write_text(json.dumps(bindings))
            argv += ["--bindings-file", str(bindings_path)]
        argv += extra_args or []
        code = cli.main(argv)
        captured = capsys.readouterr()
        envelope = json.loads(result_file.read_text()) if result_file.exists() else None
        return RunResult(code, envelope, captured.out, captured.err)

    return _run


@pytest.fixture
def inspect_source(write_script, capsys) -> Callable[[str], tuple[int, str, str]]:
    def _inspect(source: str) -> tuple[int, str, str]:
        code = cli.main(["inspect", str(write_script(source))])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _inspect


CLOUD_URL = "https://api.example.test/v1"
CLOUD_KEY = "sk-placeholder-secret-value"


@pytest.fixture
def cloud_phone(monkeypatch: pytest.MonkeyPatch) -> CloudPhone:
    """A cloud environment whose one phone shows a focused editable field of `com.example`.

    Core's real cloud driver talks to it through the SDK over a mock transport.
    """
    import mobilerun_core.async_mobilerun as core_client
    import mobilerun_sdk

    phone = CloudPhone(ui_payload(phone_state(), FOCUSED_FIELD))

    def faked(bearer: object = None, base_url: object = None) -> object:
        transport = httpx.MockTransport(phone.handle)
        return mobilerun_sdk.AsyncMobilerun(
            api_key=CLOUD_KEY,
            base_url=CLOUD_URL,
            http_client=httpx.AsyncClient(transport=transport),
        )

    monkeypatch.setattr(core_client, "new_sdk_client", faked)
    monkeypatch.setenv("MOBILERUN_BASE_URL", CLOUD_URL)
    monkeypatch.setenv("MOBILERUN_API_KEY", CLOUD_KEY)
    return phone
