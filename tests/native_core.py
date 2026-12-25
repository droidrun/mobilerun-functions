"""Real mobilerun-core 2 over a faked cloud HTTP transport.

The device under test is the real `Device` that `AsyncMobilerun.connect` returns; only the
HTTP exchange with the platform is faked. Payloads are the cloud JSON as sent and are checked
against the generated SDK models, so the fake cannot drift from the contract.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from mobilerun_sdk.types.devices.app_list_response import AppListResponseItem
from mobilerun_sdk.types.devices.state_ui_response import StateUiResponse

PACKAGE = "com.example"
CREDENTIAL_ID = "94805d07-f463-4a2d-b84d-bc4563049fe4"
DEVICE_ID = "dev-1"
PNG = b"\x89PNG-placeholder"


def spec_device(device_id=DEVICE_ID):
    """A spec'd mock of core's device that a task run can name: it has a kind and a reference."""
    from unittest.mock import AsyncMock

    from mobilerun_core import Device

    device = AsyncMock(spec=Device)
    device.kind = "device"
    device.device_id = device_id
    device.id = device_id
    return device


def credential(package=PACKAGE, name="work", *, value=None):
    """Validate the package row, then apply the metadata projection absent from the SDK."""
    from mobilerun_sdk.types.credentials.package_list_response import Data

    stored = value if value is not None else "placeholder"
    row = {
        "id": CREDENTIAL_ID, "ownerId": "org-1",
        "createdBy": None, "userId": None, "secretPath": "vault/reference",
        "packageName": package, "credentialName": name,
        "fields": [{"fieldType": "password", "value": stored}],
    }
    Data.model_validate(row)
    if value is None:
        del row["fields"][0]["value"]
    return row


_BOUNDS = {"bottom": 10, "left": 0, "right": 10, "top": 0}
_NODE = {
    "boundsInScreen": _BOUNDS, "className": "android.widget.FrameLayout",
    "contentDescription": "", "isCheckable": False, "isChecked": False, "isClickable": False,
    "isEnabled": True, "isFocusable": False, "isFocused": False, "isLongClickable": False,
    "isPassword": False, "isScrollable": False, "isSelected": False, "packageName": PACKAGE,
    "resourceId": "", "text": "",
}
FOCUSED_FIELD = {
    **_NODE, "className": "android.widget.EditText", "isEditable": True, "isFocused": True,
    "isFocusable": True, "resourceId": "user",
}
DEVICE_CONTEXT = {
    "display_metrics": {
        "density": 1.0, "densityDpi": 160, "heightPixels": 10, "scaledDensity": 1.0,
        "widthPixels": 10,
    },
    "filtering_params": {"min_element_size": 1, "overlay_offset": 0},
    "screen_bounds": {"height": 10, "width": 10},
}
APP_ROW = {
    "isSystemApp": False, "label": "Example", "packageName": PACKAGE, "versionCode": 7,
    "versionName": "1.2",
}


def phone_state(
    *, focused: bool = True, editable: bool | None = True, package: str | None = PACKAGE,
    text: str | None = "", **extra: Any,
) -> dict[str, Any]:
    """The Portal / device API wire shape (camelCase), as sent for a state request."""
    state: dict[str, Any] = {"keyboardVisible": True, **extra}
    if package is not None:
        state["packageName"] = package
    if editable is not None:
        state["isEditable"] = editable
    if focused:
        state["focusedElement"] = {"className": "android.widget.EditText", "resourceId": "user"}
        if text is not None or editable is not None:
            state["focusedElement"]["text"] = text
    return state


def ui_payload(
    wire_phone_state: dict[str, Any], tree: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The cloud `ui-state` JSON as sent (checked against the SDK model)."""
    wire_phone_state.setdefault("isEditable", False)  # required by the cloud schema
    node = _NODE if tree is None else tree
    payload = {
        "a11y_tree": node, "ime_tree": _NODE, "device_context": DEVICE_CONTEXT,
        "phone_state": wire_phone_state,
    }
    StateUiResponse.model_validate(payload)
    return payload


def local_payload(wire_phone_state: dict[str, Any], tree: dict[str, Any] | None = None) -> dict:
    """A local Portal `/state_full` body."""
    return {"a11y_tree": _NODE if tree is None else tree, "phone_state": wire_phone_state}


def real_observation(payload: dict[str, Any]) -> Any:
    """A real core 2 `Observation`: core's own Android state provider reads `payload`."""
    from mobilerun_core.devices.state.android import AndroidStateProvider
    from mobilerun_core.devices.state.native import ObservationSource

    async def read_tree(*, filter: bool) -> dict[str, Any]:
        return payload

    async def no_screenshot() -> bytes:
        raise AssertionError("an observation without a screenshot reads none")

    async def input_size(width: int, height: int) -> tuple[int, int]:
        return width, height

    def refuse(action: str, reason: str) -> Any:
        raise AssertionError(f"core refused {action}: {reason}")

    source = ObservationSource(
        device_id=DEVICE_ID,
        platform=lambda: "android",
        supported=lambda: {"get_ui_tree"},
        source_format=lambda: "portal",
        read_tree=read_tree,
        read_screenshot=no_screenshot,
        input_coordinate_size=input_size,
        refuse=refuse,
    )
    return asyncio.run(AndroidStateProvider(source).get_state())


class CloudPhone:
    """The platform's side of one cloud phone: the device record and the device actions."""

    def __init__(self, payload: dict[str, Any], *, platform: str = "android") -> None:
        self.payload = payload
        self.platform = platform
        self.requests: list[tuple[str, str, Any]] = []  # method, path?query, JSON body
        self.create_keys: list[str | None] = []
        self.ready_status = 200
        self.terminate_status = 204
        self.client_count = 0
        self.keyboard_status = 200
        self.proxy_connected: bool | None = None
        AppListResponseItem.model_validate(APP_ROW)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        query = request.url.query.decode()
        self.requests.append((request.method, f"{path}?{query}" if query else path, body))
        if path.endswith("/devices"):
            record = {"id": DEVICE_ID, "platform": self.platform, "state": "ready"}
            if request.method == "POST":
                self.create_keys.append(request.headers.get("Idempotency-Key"))
                return httpx.Response(201, json={**record, "state": "creating"})
            pagination = {
                "hasNext": False, "hasPrev": False, "page": 1, "pages": 1,
                "pageSize": 100, "total": 1,
            }
            return httpx.Response(200, json={"items": [record], "pagination": pagination})
        if path.endswith(f"/devices/{DEVICE_ID}/wait"):
            if self.ready_status != 200:
                return httpx.Response(self.ready_status, json={"message": "Device failed to boot"})
            record = {"id": DEVICE_ID, "platform": self.platform, "state": "ready"}
            return httpx.Response(200, json=record)
        if path.endswith(f"/devices/{DEVICE_ID}"):
            if request.method == "DELETE":
                if self.terminate_status == 403:
                    return httpx.Response(403, json={"message": "Subscription device"})
                return httpx.Response(self.terminate_status)
            record = {"id": DEVICE_ID, "platform": self.platform, "state": "ready"}
            return httpx.Response(200, json=record)
        if path.endswith("/capabilities"):
            capabilities = {
                "capabilities": {"proxy": self.proxy_connected is not None},
                "deviceType": "emulated",
            }
            return httpx.Response(200, json=capabilities)
        if path.endswith("/proxy") and self.proxy_connected is not None:
            return httpx.Response(200, json={"connected": self.proxy_connected})
        if path.endswith("/ui-state"):
            return httpx.Response(200, json=self.payload)
        if path.endswith("/screenshots"):
            return httpx.Response(200, content=PNG)
        if path.endswith("/apps") and request.method == "GET":
            return httpx.Response(200, json=[APP_ROW])
        if path.endswith("/keyboard") and request.method == "POST":
            if self.keyboard_status != 200:
                typed = body["text"] if body else ""
                return httpx.Response(self.keyboard_status, text=f"cannot type {typed}")
        return httpx.Response(200, json={})

    def actions(self, method: str, suffix: str) -> list[Any]:
        """The bodies of every request with this method and path suffix, in order."""
        return [
            body for sent, path, body in self.requests
            if sent == method and path.split("?")[0].endswith(suffix)
        ]

    def typed(self) -> list[str]:
        return [body["text"] for body in self.actions("POST", "/keyboard")]
