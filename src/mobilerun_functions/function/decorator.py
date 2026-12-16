"""Declare hosted functions."""

from collections.abc import Callable, Sequence
from typing import Any

from mobilerun.core.extensions import Extension  # type: ignore[import-untyped]
from mobilerun.models.webhooks import WebhookEndpoint  # type: ignore[import-untyped]

from mobilerun_functions.function.models.declaration import FunctionDeclaration
from mobilerun_functions.function.models.device import Device
from mobilerun_functions.function.models.schedule import Cron
from mobilerun_functions.function.script import Script


def script(
    *,
    device: Device | None = None,
    extensions: Sequence[Extension] = (),
    schedule: Cron | None = None,
    webhook: WebhookEndpoint | None = None,
    name: str | None = None,
) -> Callable[[Callable[..., Any]], Script]:
    declaration = FunctionDeclaration(device, tuple(extensions), schedule, webhook)

    def decorate(fn: Callable[..., Any]) -> Script:
        return Script(fn, declaration, name)

    return decorate
