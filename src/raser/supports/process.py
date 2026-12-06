"""Cleanup that runtime owners register for the end of a RASER process."""

from __future__ import annotations

from typing import Callable

_callbacks: list[Callable[[], None]] = []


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
