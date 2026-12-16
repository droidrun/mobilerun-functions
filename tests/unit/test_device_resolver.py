from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from mobilerun_functions.errors import DeviceUnavailableError
from mobilerun_functions.function.device_resolver import DeviceResolver
from mobilerun_functions.function.models.device import Device


def device(id, *, billing="subscription", state="ready", created=None):
    return NS(
        id=id,
        state=state,
        billing_strategy=billing,
        created_at=created or datetime(2024, 1, 1, tzinfo=UTC),
    )


def client(items):
    sdk = NS(
        devices=NS(list=AsyncMock(return_value=NS(items=items, pagination=NS(has_next=False))))
    )
    return sdk


async def test_resolves_subscription_and_filters_by_spec():
    sdk = client([device("sub")])
    assert await DeviceResolver(sdk).resolve(Device(os="android", country="DE")) == "sub"
    sdk.devices.list.assert_awaited_once_with(page=1, platform="android", country="DE")


async def test_prefers_subscription_to_ready_pay_as_you_go():
    sdk = client([device("minute", billing="minute"), device("sub")])
    assert await DeviceResolver(sdk).resolve(Device()) == "sub"


async def test_missing_subscription_raises():
    with pytest.raises(DeviceUnavailableError, match="No running device"):
        await DeviceResolver(client([device("minute", billing="minute", state="stopped")])).resolve(
            Device()
        )


async def test_ready_pay_as_you_go_is_usable():
    assert (
        await DeviceResolver(client([device("minute", billing="minute")])).resolve(Device())
        == "minute"
    )


async def test_stopped_subscription_reports_id():
    with pytest.raises(DeviceUnavailableError, match="stopped.*sub"):
        await DeviceResolver(client([device("sub", state="stopped")])).resolve(Device())


async def test_oldest_datetime_then_id_wins():
    late = datetime(2024, 1, 1, tzinfo=UTC)
    early = datetime(2024, 1, 1, 1, tzinfo=timezone(timedelta(hours=2)))
    sdk = client(
        [device("later", created=late), device("z", created=early), device("a", created=early)]
    )
    assert await DeviceResolver(sdk).resolve(Device()) == "a"
