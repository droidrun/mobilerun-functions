from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from .api.errors import NotAvailableError

if TYPE_CHECKING:
    import openai


class AI(Protocol):
    """OpenAI-compatible access to the platform AI, billed to the run's organization."""

    @property
    def base_url(self) -> str: ...
    @property
    def api_key(self) -> str: ...
    def openai(self) -> openai.AsyncOpenAI:
        """A new client for `base_url`; needs `mobilerun-functions[ai]`."""
        ...


# The gateway's OpenAI-compatible surface sits under the API base URL (`/v1/ai`).
AI_PATH = "/ai"


def ai_base_url(api_base_url: str) -> str:
    return api_base_url.rstrip("/") + AI_PATH


@dataclass(frozen=True)
class AIAdapter:
    base_url: str
    api_key: str = field(repr=False)

    def openai(self) -> openai.AsyncOpenAI:
        try:
            from openai import AsyncOpenAI
        except ImportError:
            raise NotAvailableError("ai", "install mobilerun-functions[ai]") from None
        return AsyncOpenAI(base_url=self.base_url, api_key=self.api_key)


class FakeAI:
    """An `AI` port with placeholder settings; `openai()` needs the `openai` package."""

    def __init__(
        self, base_url: str = "https://ai.example.test/v1/ai", api_key: str = "fake-api-key"
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def api_key(self) -> str:
        return self._api_key

    def openai(self) -> openai.AsyncOpenAI:
        return AIAdapter(self._base_url, self._api_key).openai()
