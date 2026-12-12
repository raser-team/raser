"""Process resources and cleanup for RASER."""

from __future__ import annotations

import re
from typing import Callable

LOCAL_WORKERS_ENV = "RASER_LOCAL_WORKERS"
_POSITIVE_INT = re.compile(r"[0-9]+")
_callbacks: list[Callable[[], None]] = []


def positive_env_int(text: str | None, *, cap: int) -> int | None:
    """Read a positive decimal integer, saturating at cap before conversion."""
    if not text:
        return None
    stripped = text.strip()
    if not _POSITIVE_INT.fullmatch(stripped):
        return None
    digits = stripped.lstrip("0")
    if not digits:
        return None
    if len(digits) > len(str(cap)):
        return cap
    return min(cap, int(digits))


def at_process_end(callback: Callable[[], None]) -> None:
    if callback not in _callbacks:
        _callbacks.append(callback)


def close() -> None:
    """Run the registered callbacks, latest registration first. A callback
    is taken off the list before it runs, so each runs once however many
    calls of close(), nested or from other threads, are under way."""
    while True:
        try:
            callback = _callbacks.pop()
        except IndexError:
            return
        callback()
