"""How generation() reads the counts that asked() validated."""

import pytest

from raser.core.deposit.generation import asked, generation


def _numbers(events, limit=10):
    """The events generation() yields while each yielded event is recorded."""
    recorded: list[int] = []
    numbers = []
    for number in generation(events, None, limit, lambda: len(recorded)):
        numbers.append(number)
        recorded.append(number)
    return numbers


def test_a_count_is_taken_the_way_asked_validated_it() -> None:
    # asked() reads "2" and 2.5 as int(); generation() must count the same way
    assert asked("2", None, 10) is None
    assert _numbers("2") == [0, 1]
    assert _numbers(2.5) == [0, 1]


def test_integer_counts_are_unchanged() -> None:
    assert _numbers(3) == [0, 1, 2]
    assert list(generation(None, 2, 10, lambda: 0)) == [0, 1]


def test_the_limit_is_taken_the_way_asked_validated_it() -> None:
    # asked() reads 2.5 as the 2 it counts; the third event is over the limit
    with pytest.raises(RuntimeError, match="limit of 2 generated events"):
        _numbers(5, limit=2.5)
