"""Temporary core adapter; replaced by the framework factory when it ships."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..bindings import UIState
from ..errors import NotAvailableError

if TYPE_CHECKING:
    from mobilerun_core.models.apps import InstalledApp
    from mobilerun_core.models.elements import Observation

SCREENSHOT_PREFIX = "mobilerun-screenshot-"
# `raw_state["phone_state"]` carries the driver's wire keys, camelCase in the Portal and cloud
# JSON; the snake_case names are what the guard reads first, then these.
_LEGACY_PHONE_KEYS = {
    "focused_element": "focusedElement",
    "is_editable": "isEditable",
}


def phone_field(phone_state: dict[str, Any], key: str) -> Any:
    """Read a phone_state fact under its snake_case `key`, else under its camelCase wire name."""
    if key in phone_state:
        return phone_state[key]
    return phone_state.get(_LEGACY_PHONE_KEYS[key])


class _Snapshot:
    def __init__(self, observation: Observation, width: int, height: int) -> None:
        nodes = (element.raw for element in observation.elements or ())
        self.elements: list[dict[str, Any]] = [node for node in nodes if node is not None]
        self.formatted_text = json.dumps(self.elements, ensure_ascii=False)
        self.phone_state: dict[str, Any] = (observation.raw_state or {}).get("phone_state") or {}
        focused = phone_field(self.phone_state, "focused_element")
        text = focused.get("text") if isinstance(focused, dict) else None
        self.focused_text = "" if text is None else str(text)
        self.screen_width = width
        self.screen_height = height


class StateAdapter:
    def __init__(self, core: Any) -> None:
        self._core = core
        self._current: UIState | None = None

    async def refresh(self) -> UIState:
        observation = await asyncio.to_thread(self._core.ui)
        width, height = await asyncio.to_thread(self._core.screen_size)
        self._current = _Snapshot(observation, width, height)
        return self._current

    @property
    def current(self) -> UIState:
        if self._current is None:
            raise NotAvailableError(
                "device.state.current",
                "UI state has not been refreshed; call await device.state.refresh()",
            )
        return self._current


def _is_screenshot_temp_file(path: Path) -> bool:
    """Only the core's own temp file is a path; anything else is base64 (a JPEG starts `/9j/`)."""
    in_temp_dir = path.parent == Path(tempfile.gettempdir())
    return in_temp_dir and path.name.startswith(SCREENSHOT_PREFIX)


def _app_row(app: InstalledApp) -> dict[str, str]:
    """An `InstalledApp` as a `list_apps` row."""
    row = {
        "package_name": app.identity.app_id,
        "label": app.name,
        "version_name": app.identity.version_name,
        "version_code": app.identity.version_code,
        "is_system_app": app.is_system_app,
    }
    return {key: str(value) for key, value in row.items() if value is not None}


class DeviceAdapter:
    def __init__(self, core: Any, device_id: str | None) -> None:
        self._core = core
        self.device_id = device_id
        self._state = StateAdapter(core)

    @property
    def state(self) -> StateAdapter:
        return self._state

    async def screenshot(self, hide_overlay: bool = True) -> bytes:
        value = await asyncio.to_thread(self._core.screenshot, hide_overlay=hide_overlay)
        path = Path(value)
        if _is_screenshot_temp_file(path):
            try:
                return await asyncio.to_thread(path.read_bytes)
            finally:
                await asyncio.to_thread(path.unlink)
        return base64.b64decode(value, validate=True)

    async def tap(self, x: int, y: int) -> None:
        await asyncio.to_thread(self._core.tap, x, y)

    async def swipe(
        self, x1: int, y1: int, x2: int, y2: int, duration_ms: float = 1000
    ) -> None:
        await asyncio.to_thread(self._core.swipe, x1, y1, x2, y2, ms=int(duration_ms))

    async def drag(
        self, x1: int, y1: int, x2: int, y2: int, duration: float = 3.0
    ) -> None:
        await self.swipe(x1, y1, x2, y2, duration * 1000)

    async def input_text(
        self, text: str, clear: bool = False, stealth: bool = False, wpm: int = 0
    ) -> bool:
        await asyncio.to_thread(
            self._core.type, text, clear=clear, humanize=stealth, wpm=wpm or None
        )
        return True

    async def press_button(self, button: str) -> None:
        await asyncio.to_thread(self._core.key, button)

    async def press_key_code(self, key_code: int) -> None:
        await asyncio.to_thread(self._core.key, key_code)

    async def start_app(self, package: str, activity: str | None = None) -> str:
        await asyncio.to_thread(self._core.start_app, package, activity=activity)
        return ""

    async def list_apps(self, include_system: bool = False) -> list[dict[str, str]]:
        apps = await asyncio.to_thread(self._core.list_apps, include_system_apps=include_system)
        return [_app_row(app) for app in apps]

    async def push_file(self, source: bytes | str | os.PathLike[str], device_path: str) -> None:
        await asyncio.to_thread(self._core.push_file, source, device_path)

    async def pull_file(self, device_path: str) -> bytes:
        result: bytes = await asyncio.to_thread(self._core.pull_file, device_path)
        return result

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
