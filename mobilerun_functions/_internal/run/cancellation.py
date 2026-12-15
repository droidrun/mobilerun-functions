"""Translate SIGTERM into a remembered cancellation request."""

from __future__ import annotations

import signal
from typing import Any

CANCELLED_MESSAGE = "terminated by signal"


class _Cancelled(BaseException):
    """Raised in the main thread by the SIGTERM handler; not an `Exception`, so script code
    that catches `Exception` does not swallow it."""


class _Cancellation:
    """Turns SIGTERM into `_Cancelled` in the main thread and remembers that it arrived.

    A script may swallow `_Cancelled` (`finally: return`), so `requested` decides the outcome.
    """

    def __init__(self) -> None:
        self.armed = True
        self.requested = False
        self._previous: Any = None  # the handler to restore; `None` if none was installed

    def _handle(self, signum: int, frame: Any) -> None:
        self.requested = True
        if self.armed:
            self.armed = False
            raise _Cancelled

    def install(self) -> None:
        try:
            self._previous = signal.signal(signal.SIGTERM, self._handle)
        except ValueError:
            pass  # not the main thread: signals cannot be handled here

    def disarm(self) -> None:
        self.armed = False

    def restore(self) -> None:
        if self._previous is not None:
            signal.signal(signal.SIGTERM, self._previous)
