"""Static declaration attached to a function."""

from dataclasses import dataclass

from mobilerun.core.extensions import Extension  # type: ignore[import-untyped]
from mobilerun.models.webhooks import WebhookEndpoint  # type: ignore[import-untyped]

from mobilerun_functions.function.models.device import Device
from mobilerun_functions.function.models.schedule import Cron


@dataclass(frozen=True)
class FunctionDeclaration:
    device: Device | None = None
    extensions: tuple[Extension, ...] = ()
    schedule: Cron | None = None
    webhook: WebhookEndpoint | None = None
