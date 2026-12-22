"""Scripts manage cloud devices through Core and the real SDK over a mock transport."""

import textwrap

import pytest
from mobilerun_core import DriverDevice
from native_core import DEVICE_ID
from test_bindings import source

from mobilerun_functions.testing import run_script as run_with_ports

CREATE = 'await ctx.devices.create(name="worker", device_type="android_cloud_phone")'
DEVICE_PATH = f"/v1/devices/{DEVICE_ID}"


def devices_script(body, *, before=""):
    return source(
        "devices: Devices",
        textwrap.indent(body.strip(), "    ").lstrip(),
        before="\nfrom mobilerun_core import DriverDevice\n" + before,
    )


def test_create_waits_and_returns_a_lazy_core_device(cloud_phone, run_script):
    result = run_script(devices_script(
        'phone = await ctx.devices.create(name="worker", device_type="android_cloud_phone", '
        'body_country="NL", idempotency_key="create-worker")\n'
        'print(isinstance(phone, DriverDevice), phone.id)'
    ))
    assert result.code == 0, result.envelope
    assert result.out == f"True {DEVICE_ID}\n"
    assert cloud_phone.create_keys == ["create-worker"]
    assert cloud_phone.requests == [
        ("POST", "/v1/devices?deviceType=android_cloud_phone", {"name": "worker", "country": "NL"}),
        ("GET", f"{DEVICE_PATH}/wait", None),
        ("GET", DEVICE_PATH, None),
    ]


def test_failed_readiness_disposes_the_device_and_preserves_the_sdk_error(cloud_phone, run_script):
    cloud_phone.ready_status = 400
    result = run_script(devices_script(
        f"try:\n    {CREATE}\n"
        "except ObjectReadyError as exc:\n"
        "    print(exc.id, exc.cause.status_code, exc.disposed)\n"
        "else:\n    raise AssertionError('device is still booting')",
        before="\nfrom mobilerun_sdk.sdk import ObjectReadyError\n",
    ))
    assert result.code == 0, result.envelope
    assert result.out == f"{DEVICE_ID} 400 True\n"
    assert cloud_phone.actions("DELETE", DEVICE_PATH) == [{}]


def test_run_closes_the_created_handle_without_terminating(cloud_phone, run_script, monkeypatch):
    closed = []
    original = DriverDevice.aclose

    async def close(device):
        closed.append(device.id)
        await original(device)

    monkeypatch.setattr(DriverDevice, "aclose", close)
    result = run_script(devices_script(CREATE))
    assert result.code == 0, result.envelope
    assert closed == [DEVICE_ID]
    assert cloud_phone.actions("DELETE", DEVICE_PATH) == []


@pytest.mark.parametrize("status", [204, 403])
def test_terminate_preserves_the_api_result(cloud_phone, run_script, status):
    cloud_phone.terminate_status = status
    result = run_script(devices_script(
        f"try:\n    await ctx.devices.terminate({DEVICE_ID!r})\n"
        "except PermissionDeniedError as exc:\n    print(exc.status_code)\n"
        "else:\n    print('terminated')",
        before="\nfrom mobilerun_sdk import PermissionDeniedError\n",
    ))
    assert result.code == 0, result.envelope
    assert result.out.strip() == ("403" if status == 403 else "terminated")
    assert cloud_phone.requests == [("DELETE", DEVICE_PATH, {})]


@pytest.mark.parametrize("connect", [{"country": "NL"}, {"id": "proxy-1"}], ids=["country", "id"])
def test_create_only_attaches_existing_connect_proxies(cloud_phone, run_script, connect):
    result = run_script(devices_script(
        f"try:\n    await ctx.devices.create(proxy={{'connect': {connect!r}}})\n"
        "except ValueError:\n    print('refused')"
    ))
    assert result.code == 0, result.envelope
    if "country" in connect:
        assert result.out == "refused\n"
        assert cloud_phone.requests == []
    else:
        assert result.out == ""
        assert cloud_phone.actions("POST", "/devices") == [{"proxy": {"connect": connect}}]


def test_get_opens_a_core_device(cloud_phone, run_script):
    result = run_script(devices_script(
        f"phone = await ctx.devices.get({DEVICE_ID!r})\n"
        "print(isinstance(phone, DriverDevice), phone.id)"
    ))
    assert result.code == 0, result.envelope
    assert result.out == f"True {DEVICE_ID}\n"
    assert cloud_phone.requests == [("GET", DEVICE_PATH, None)]


def test_list_applies_filters_and_yields_core_devices(cloud_phone, run_script):
    result = run_script(devices_script(
        'async for phone in ctx.devices.list(name="worker"):\n'
        "    print(isinstance(phone, DriverDevice), phone.id)"
    ))
    assert result.code == 0, result.envelope
    assert result.out == f"True {DEVICE_ID}\n"
    assert len(cloud_phone.requests) == 1
    method, path, _ = cloud_phone.requests[0]
    assert method == "GET"
    assert path.startswith("/v1/devices?")
    assert "name=worker" in path


def test_devices_shares_the_run_devices_client(cloud_phone, run_script):
    result = run_script(
        source("phone: Device\ndevices: Devices", "pass"),
        extra_args=["--device-id", DEVICE_ID],
    )
    assert result.code == 0, result.envelope
    assert cloud_phone.client_count == 1


def test_devices_requires_a_cloud_key_before_main(cloud_phone, run_script, monkeypatch):
    monkeypatch.delenv("MOBILERUN_API_KEY")
    result = run_script(devices_script("print('main')"))
    assert result.code == 1
    assert "devices" in result.envelope["error"]["message"]
    assert "set MOBILERUN_API_KEY" in result.envelope["error"]["message"]
    assert result.out == ""
    assert cloud_phone.requests == []


def test_script_can_supply_its_own_devices_fake(write_script, monkeypatch):
    monkeypatch.delenv("MOBILERUN_API_KEY", raising=False)

    class Fake:
        async def create(self, *, name, device_type):
            assert (name, device_type) == ("worker", "android_cloud_phone")

    envelope = run_with_ports(write_script(devices_script(CREATE)), devices=Fake())
    assert envelope["ok"]


def test_query_country_keeps_the_sdk_type_error(cloud_phone, run_script):
    result = run_script(devices_script(
        "try:\n    await ctx.devices.create(query_country='NL')\n"
        "except TypeError as exc:\n    print(exc)\n"
        "else:\n    raise AssertionError('SDK accepted query_country')"
    ))
    assert result.code == 0, result.envelope
    assert "AsyncDeviceManager.create()" in result.out
    assert "unexpected keyword argument 'query_country'" in result.out
    assert cloud_phone.requests == []


def test_create_requires_sdk_readiness(cloud_phone, run_script):
    result = run_script(devices_script(
        "try:\n    await ctx.devices.create(wait_ready=False)\n"
        "except TypeError as exc:\n    print(exc)"
    ))
    assert result.code == 0, result.envelope
    assert "unexpected device create arguments: wait_ready" in result.out
    assert cloud_phone.requests == []
