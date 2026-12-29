"""Scripts manage cloud devices through Core and the real SDK over a mock transport."""

import asyncio
import logging
import textwrap

import httpx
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


def test_create_waits_and_returns_a_lazy_core_device(cloud_phone, run_script, monkeypatch):
    wait_timeouts = []
    handle = cloud_phone.handle

    def observe_wait(request):
        if request.url.path == f"{DEVICE_PATH}/wait":
            wait_timeouts.append(request.extensions["timeout"]["read"])
        return handle(request)

    monkeypatch.setattr(cloud_phone, "handle", observe_wait)
    result = run_script(devices_script(
        'phone = await ctx.devices.create(name="worker", device_type="android_cloud_phone", '
        'body_country="NL", idempotency_key="create-worker")\n'
        'print(isinstance(phone, DriverDevice), phone.id)'
    ))
    assert result.code == 0, result.envelope
    assert result.out == f"True {DEVICE_ID}\n"
    assert wait_timeouts == [pytest.approx(180, abs=1)]
    assert cloud_phone.create_keys == ["create-worker"]
    assert cloud_phone.requests == [
        ("POST", "/v1/devices?deviceType=android_cloud_phone", {"name": "worker", "country": "NL"}),
        ("GET", f"{DEVICE_PATH}/wait", None),
        ("GET", DEVICE_PATH, None),
    ]


def test_create_deletes_device_after_explicit_readiness_timeout(
    cloud_phone, run_script, monkeypatch,
):
    wait_timeouts = []
    handle = cloud_phone.handle

    async def hold_readiness(request):
        response = handle(request)
        if request.url.path == f"{DEVICE_PATH}/wait":
            wait_timeouts.append(request.extensions["timeout"]["read"])
            await asyncio.wait_for(asyncio.Event().wait(), timeout=1)
        return response

    monkeypatch.setattr(cloud_phone, "handle", hold_readiness)
    result = run_script(devices_script(
        "try:\n    await ctx.devices.create(ready_timeout=0.1)\n"
        "except ObjectReadyError as exc:\n"
        "    print(type(exc.cause).__name__, exc.disposed)",
        before="\nfrom mobilerun_functions import ObjectReadyError\n",
    ))
    assert result.code == 0, result.envelope
    assert result.out == "WaitTimeoutError True\n"
    assert wait_timeouts == [pytest.approx(0.1, abs=0.09)]
    assert cloud_phone.actions("DELETE", DEVICE_PATH) == [{}]


def test_failed_readiness_disposes_the_device_and_preserves_the_sdk_error(cloud_phone, run_script):
    cloud_phone.ready_status = 400
    result = run_script(devices_script(
        f"try:\n    {CREATE}\n"
        "except ObjectReadyError as exc:\n"
        "    print(exc.id, exc.cause.status_code, exc.disposed)\n"
        "else:\n    raise AssertionError('device is still booting')",
        before="\nfrom mobilerun_functions import ObjectReadyError\n",
    ))
    assert result.code == 0, result.envelope
    assert result.out == f"{DEVICE_ID} 400 True\n"
    assert cloud_phone.actions("DELETE", DEVICE_PATH) == [{}]


def test_undisposed_readiness_failure_names_the_device(cloud_phone, run_script):
    cloud_phone.ready_status = 400
    cloud_phone.terminate_status = 403
    result = run_script(devices_script(CREATE))

    assert result.code == 1
    assert "ObjectReadyError" in result.envelope["error"]["message"]
    assert f"Device {DEVICE_ID} was not deleted" in result.err


@pytest.mark.parametrize(("cancelled", "delete_status"), [
    (False, 204),
    (False, 403),
    (True, 204),
], ids=["get-fails", "cleanup-fails", "get-cancelled"])
def test_create_disposes_after_failed_get(
    cloud_phone, run_script, monkeypatch, cancelled, delete_status
):
    cloud_phone.terminate_status = delete_status
    handle = cloud_phone.handle

    async def fail_get(request):
        response = handle(request)
        if request.method != "GET" or request.url.path != DEVICE_PATH:
            return response
        if cancelled:
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        return httpx.Response(400, json={"message": "Device metadata unavailable"})

    monkeypatch.setattr(cloud_phone, "handle", fail_get)
    result = run_script(devices_script(
        f"try:\n    {CREATE}\n"
        "except (APIStatusError, CancelledError) as exc:\n"
        "    print(type(exc).__name__, getattr(exc, 'status_code', None))\n"
        "    print(*exc.__notes__)\n"
        "    if isinstance(exc, CancelledError):\n"
        "        assert exc.__context__ is None\n"
        "else:\n    raise AssertionError('device handle returned')",
        before="\nfrom asyncio import CancelledError\n"
        "from mobilerun_core.domains.cloud import APIStatusError\n",
    ))

    assert result.code == 0, result.envelope
    error = "CancelledError None" if cancelled else "BadRequestError 400"
    assert result.out == f"{error}\nCreated device: {DEVICE_ID}\n"
    assert cloud_phone.actions("DELETE", DEVICE_PATH) == [{}]


def test_create_detaches_proxy_password_from_diagnostics(
    cloud_phone, run_script, monkeypatch, tmp_path, caplog
):
    password = "mock-proxy-password-canary"
    handle = cloud_phone.handle

    def reject(request):
        response = handle(request)
        if request.method == "POST" and request.url.path == "/v1/devices":
            proxy = cloud_phone.actions("POST", "/devices")[0]["proxy"]["socks5"]
            return httpx.Response(422, json={"detail": [{"value": proxy}]})
        return response

    monkeypatch.setattr(cloud_phone, "handle", reject)
    monkeypatch.setenv("TEST_PROXY_PASSWORD", password)
    caplog.set_level(logging.DEBUG)
    result = run_script(devices_script(
        "proxy = {'socks5': {'host': 'proxy.example.test', 'port': 1080,\n"
        "                   'user': 'test', 'password': os.environ['TEST_PROXY_PASSWORD']}}\n"
        "try:\n    await ctx.devices.create(proxy=proxy)\n"
        "except CloudLifecycleError as exc:\n"
        "    assert exc.status_code == 422\n"
        "    assert exc.__context__ is None\n"
        "    print(repr(exc.__cause__))\n"
        "    raise",
        before="\nimport os\nfrom mobilerun_functions import CloudLifecycleError\n",
    ))

    assert result.code == 1
    assert "CloudLifecycleError" in result.envelope["error"]["message"]
    assert "CloudRequestError" in result.out
    for diagnostic in (result.out, result.err, caplog.text, (tmp_path / "out.json").read_text()):
        assert password not in diagnostic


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
        "except CloudLifecycleError as exc:\n    print(exc.status_code)\n"
        "else:\n    print('terminated')",
        before="\nfrom mobilerun_functions import CloudLifecycleError\n",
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
