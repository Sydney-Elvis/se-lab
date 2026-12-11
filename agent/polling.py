"""Tier A bounded polling. Consumers choose observations, readiness rules and error presentation."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def wait_for(predicate: Callable[[], T], *, timeout: float, interval: float = 2.0, what: str = "condition") -> T:
    if timeout < 0 or interval <= 0:
        raise ValueError("Timeout must be nonnegative and interval must be positive.")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
    raise TimeoutError(f"Timed out after {timeout:.0f}s waiting for {what}")
