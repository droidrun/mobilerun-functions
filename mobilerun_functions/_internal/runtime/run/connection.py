"""Capture connection choices before importing user code."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from ..api.errors import NotAvailableError

# Set by the platform. The key is a placeholder; the platform attaches the real credential
# to outbound API requests, so this package never handles a real one.
API_BASE_URL_ENV = "MOBILERUN_BASE_URL"
API_KEY_ENV = "MOBILERUN_API_KEY"
PLATFORM_ENV = "MOBILERUN_FUNCTIONS_ENV"
CLOUD_BASE_URL = "https://api.mobilerun.ai/v1"


def _cloud_connection() -> tuple[str | None, str | None]:
    return os.environ.get(API_BASE_URL_ENV) or None, os.environ.get(API_KEY_ENV) or None


@dataclass(frozen=True)
class Connection:
    cloud: bool
    base_url: str | None
    api_key: str | None = field(repr=False)
    # Cloud because the platform runs the function (a run holds the device), not because of --cloud.
    platform: bool = False
    # --cloud selects public routes but cannot enable local-only bindings on a hosted run.
    hosted: bool = False

    @classmethod
    def capture(cls, force_cloud: bool) -> Connection:
        on_platform = os.environ.get(PLATFORM_ENV) == "cloud"
        cloud = force_cloud or on_platform
        platform = on_platform and not force_cloud
        base_url, api_key = _cloud_connection()
        use_default_base = not base_url and (force_cloud or not on_platform)
        if use_default_base:
            base_url = CLOUD_BASE_URL
        return cls(
            cloud=cloud, base_url=base_url, api_key=api_key, platform=platform, hosted=on_platform
        )

    def require_cloud(self, member: str) -> tuple[str, str]:
        if not self.api_key:
            raise NotAvailableError(member, f"set {API_KEY_ENV}")
        base_url = self.base_url
        if not base_url:
            raise NotAvailableError(member, f"set {API_BASE_URL_ENV}")
        return base_url, self.api_key
