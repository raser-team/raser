"""How many events a source generates."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import numpy as np

_UNSET = object()


def validate_par_num(value: Any) -> int:
    """Validate that `par_num` is a positive non-boolean integer."""
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, (int, np.integer))
        or int(value) < 1
    ):
        raise ValueError(f"par_num must be a positive integer, not {value!r}")
    return int(value)


def _require_positive_int(value: Any, name: str) -> int:
    """Validate that a count is a positive non-boolean integer."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"the {name} asked for must be an integer, not {value!r}")
    number = int(value)
    if number < 1:
        raise ValueError(f"the {name} asked for are {number}: at least 1")
    return number


def asked(events: int | None, generated: int | None, limit: int) -> None:
    """Either `events`, the recorded events asked for, or `generated`, the
    events to generate, is given: not both, not neither. That number and
    `limit`, the most events generated for `events`, are positive non-boolean
    integers."""
    if (events is None) == (generated is None):
        raise ValueError(
            f"either the recorded events ({events}) or the generated events "
            f"({generated}) are asked for, not both and not neither"
        )
    for name, number in (("recorded events", events), ("generated events", generated), ("generated_limit", limit)):
        if number is not None:
            _require_positive_int(number, name)


def too_few(events: int, recorded: int, generated: int) -> RuntimeError:
    """The error of a source that generated its limit without recording the
    events asked for."""
    return RuntimeError(
        f"{recorded} of the {events} events asked for were recorded when the limit of "
        f"{generated} generated events was reached: {recorded / generated:.3g} of the "
        "generated events are recorded. Ask for fewer events, or raise generated_limit"
    )


def generation(
    events: int | None, generated: int | None, limit: int, recorded: Callable[[], int]
) -> Iterator[int]:
    """The numbers of the events to generate, from 0: `generated` of them,
    or as many as it takes until `recorded()` is `events`, at most `limit`."""
    asked(events, generated, limit)
    if generated is not None:
        yield from range(int(generated))
        return
    # asked() has refused a call with neither count, so `events` is not None;
    # it validated both counts by int(), which is also how they are counted.
    assert events is not None
    target = int(events)
    cap = int(limit)
    number = 0
    while recorded() < target:
        if number >= cap:
            raise too_few(target, recorded(), number)
        yield number
        number += 1
