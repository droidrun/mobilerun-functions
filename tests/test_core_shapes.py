"""The guard and the snapshot read the phone state the way mobilerun-core really emits it.

The states below go through core's own conversions (cloud: the SDK's `StateUiResponse` model and
core's `to_dict`; local: core's `_normalize_tree`). Both are imported here at module level, before
any test replaces `mobilerun_core` with the `fake_core` stub.
"""

from __future__ import annotations

import asyncio
import types
from typing import Any

import pytest
from mobilerun_core._a11y import UiState
from mobilerun_core._utils import to_dict
from mobilerun_core.connection.framework import _normalize_tree
from mobilerun_sdk.types.devices.state_ui_response import StateUiResponse

from mobilerun_functions import NotAvailableError
from mobilerun_functions._adapters.credentials import Credential, CredentialsAdapter
from mobilerun_functions._adapters.device import DeviceAdapter

PACKAGE = "com.example"
NOT_FOCUSED = "no text field is focused; tap the field before typing a credential"
NOT_FOREGROUND = "the bound package is not in the foreground; open it first"

_BOUNDS = {"bottom": 10, "left": 0, "right": 10, "top": 0}
_NODE = {
    "boundsInScreen": _BOUNDS, "className": "android.widget.FrameLayout",
    "contentDescription": "", "isCheckable": False, "isChecked": False, "isClickable": False,
    "isEnabled": True, "isFocusable": False, "isFocused": False, "isLongClickable": False,
    "isPassword": False, "isScrollable": False, "isSelected": False, "packageName": PACKAGE,
    "resourceId": "", "text": "",
}


def phone_state(*, focused: bool, editable: bool | None, package: str, text: str | None) -> dict:
    """The Portal / device API wire shape (camelCase), as sent for a state request."""
    state: dict[str, Any] = {"keyboardVisible": True, "packageName": package}
    if editable is not None:
        state["isEditable"] = editable
    if focused:
        state["focusedElement"] = {"className": "android.widget.EditText", "resourceId": "user"}
        if text is not None or editable is not None:
            state["focusedElement"]["text"] = text
    return state


def cloud_state(wire_phone_state: dict) -> UiState:
    """Cloud: wire JSON -> SDK model -> core's to_dict -> UiState (`MobilerunCloud.ui`)."""
    wire_phone_state.setdefault("isEditable", False)  # required by the cloud schema
    payload = {
        "a11y_tree": _NODE,
        "ime_tree": _NODE,
        "device_context": {
            "display_metrics": {
                "density": 1.0, "densityDpi": 160, "heightPixels": 10, "scaledDensity": 1.0,
                "widthPixels": 10,
            },
            "filtering_params": {"min_element_size": 1, "overlay_offset": 0},
            "screen_bounds": {"height": 10, "width": 10},
        },
        "phone_state": wire_phone_state,
    }
    return UiState(to_dict(StateUiResponse.model_validate(payload)))


def local_state(wire_phone_state: dict) -> UiState:
    """Local: a Portal-shaped dict through core's normalisation."""
    return _normalize_tree(
        {"a11y_tree": _NODE, "phone_state": wire_phone_state}, platform="android"
    )


PATHS = pytest.mark.parametrize("build", [cloud_state, local_state], ids=["cloud", "local"])


class Run:
    def __init__(self, ui: UiState) -> None:
        self.typed: list[str] = []
        core = types.SimpleNamespace(
            ui=lambda: ui, screen_size=lambda: (10, 10),
            type=lambda text, **kwargs: self.typed.append(text),
        )
        self.device = DeviceAdapter(core, "dev-1")
        self.guard = CredentialsAdapter([Credential(PACKAGE, "work", {"password": "pw"})], PACKAGE)
        self.guard.run_device = self.device  # type: ignore[assignment]

    def type_field(self, device: Any = None) -> None:
        asyncio.run(self.guard.type_field(device or self.device, "password"))  # type: ignore[arg-type]


def run_for(build, **overrides: Any) -> Run:
    facts = {"focused": True, "editable": True, "package": PACKAGE, "text": ""} | overrides
    return Run(build(phone_state(**facts)))


@PATHS
def test_a_focused_editable_field_in_the_bound_package_is_typed(build):
    run = run_for(build)
    run.type_field()
    assert run.typed == ["pw"]


@PATHS
@pytest.mark.parametrize("overrides,message", [
    ({"editable": False}, NOT_FOCUSED),
    ({"editable": None}, NOT_FOCUSED),
    ({"focused": False}, NOT_FOCUSED),
    ({"package": "com.other"}, NOT_FOREGROUND),
], ids=["not-editable", "editable-absent", "no-focused-element", "other-package"])
def test_every_guard_still_refuses(build, overrides, message):
    run = run_for(build, **overrides)
    with pytest.raises(NotAvailableError) as refused:
        run.type_field()
    assert message in str(refused.value)
    assert run.typed == []


@PATHS
def test_a_device_that_is_not_the_runs_device_is_refused(build):
    run = run_for(build)
    with pytest.raises(NotAvailableError, match="device is not the run's device"):
        run.type_field(DeviceAdapter(object(), "other"))
    assert run.typed == []


@PATHS
@pytest.mark.parametrize("text,expected", [(None, ""), ("", ""), ("alice", "alice")])
def test_focused_text_is_the_field_text_and_never_none(build, text, expected):
    run = run_for(build, text=text)
    state = asyncio.run(run.device.state.refresh())
    assert state.focused_text == expected


def test_a_state_without_a_focused_element_has_empty_focused_text():
    state = asyncio.run(run_for(local_state, focused=False).device.state.refresh())
    assert state.focused_text == ""


def test_the_legacy_camel_case_keys_are_still_read():
    ui = {"phone_state": {"focusedElement": {"text": "x"}, "isEditable": True, "app_id": PACKAGE}}
    core = types.SimpleNamespace(
        ui=lambda: types.SimpleNamespace(nodes=[], get=ui.get), screen_size=lambda: (10, 10),
        type=lambda text, **kwargs: None,
    )
    device = DeviceAdapter(core, "dev-1")
    guard = CredentialsAdapter([Credential(PACKAGE, "work", {"password": "pw"})], PACKAGE)
    guard.run_device = device  # type: ignore[assignment]
    asyncio.run(guard.type_field(device, "password"))  # type: ignore[arg-type]
    assert asyncio.run(device.state.refresh()).focused_text == "x"


def raw_run(phone_state_: dict[str, Any]) -> Run:
    """A run whose core returns `phone_state_` as is, so both key shapes can be mixed."""
    ui = types.SimpleNamespace(nodes=[], get={"phone_state": phone_state_}.get)
    return Run(ui)  # type: ignore[arg-type]


FOCUS = {"className": "android.widget.EditText", "text": "x"}


@pytest.mark.parametrize("state", [
    {"is_editable": False, "isEditable": True, "focused_element": FOCUS, "app_id": PACKAGE},
    {"is_editable": True, "focused_element": None, "focusedElement": FOCUS, "app_id": PACKAGE},
    {"is_editable": 1, "focused_element": FOCUS, "app_id": PACKAGE},
    {"is_editable": "true", "focused_element": FOCUS, "app_id": PACKAGE},
    {"isEditable": 1, "focusedElement": FOCUS, "app_id": PACKAGE},
    {"isEditable": "true", "focusedElement": FOCUS, "app_id": PACKAGE},
], ids=["snake-false-camel-true", "snake-null-focus", "snake-1", "snake-true-string",
        "camel-1", "camel-true-string"])
def test_conflicting_or_non_boolean_facts_refuse(state):
    run = raw_run(state)
    with pytest.raises(NotAvailableError) as refused:
        run.type_field()
    assert NOT_FOCUSED in str(refused.value)
    assert run.typed == []


def test_the_snake_focused_element_wins_over_the_camel_one():
    run = raw_run({
        "focused_element": {"text": "snake"}, "focusedElement": {"text": "camel"},
        "is_editable": True, "app_id": PACKAGE,
    })
    assert asyncio.run(run.device.state.refresh()).focused_text == "snake"
