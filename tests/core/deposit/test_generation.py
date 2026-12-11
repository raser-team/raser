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


@pytest.mark.parametrize("bad", ["2", 2.5, 2.0, True, False])
def test_non_integer_counts_are_rejected(bad) -> None:
    with pytest.raises(ValueError, match="recorded events asked for must be an integer"):
        asked(bad, None, 10)
    with pytest.raises(ValueError, match="recorded events asked for must be an integer"):
        _numbers(bad)
    with pytest.raises(ValueError, match="generated events asked for must be an integer"):
        list(generation(None, bad, 10, lambda: 0))


def test_integer_counts_are_unchanged() -> None:
    assert _numbers(3) == [0, 1, 2]
    assert list(generation(None, 2, 10, lambda: 0)) == [0, 1]


@pytest.mark.parametrize("bad", ["2", 2.5, 2.0, True, False])
def test_non_integer_limit_is_rejected(bad) -> None:
    with pytest.raises(ValueError, match="generated_limit asked for must be an integer"):
        _numbers(5, limit=bad)
