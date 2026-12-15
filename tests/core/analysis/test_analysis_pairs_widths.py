import numpy as np
import pytest

from raser.core.analysis.pairs import pair_timing


# Deliberate change: only too few values kept apart, so that B differences of
# no median absolute deviation take the widths of S and S+B down with them.
@pytest.mark.parametrize("spread", [0, 9], ids=["all equal", "13 equal and 9 spread"])
def test_b_of_no_spread_leaves_the_widths_of_s_and_all(spread) -> None:
    generator = np.random.default_rng(3)
    b = np.concatenate([np.full(20 - spread // 9 * 7, 5e-9), 5e-9 + generator.normal(0, 1e-9, spread)])
    a = np.concatenate([generator.normal(0, 50e-12, 100), b])
    count = len(a)
    keys = [(0, event) for event in range(count)]
    times = {position: {"job": np.zeros(count), "event": np.arange(float(count)), "ToA": value, "CoG": value, "CFD50": value}
             for position, value in (("a", a), ("b", np.zeros(count)))}
    selected = {position: {key: row for row, key in enumerate(keys)} for position in "ab"}
    noise = {"a": {key: (key[1] >= 100, 100) for key in keys}, "b": {key: (False, 100) for key in keys}}
    result, _ = pair_timing(times, selected, noise, {}, {}, None, count)

    widths = result["differences"]["a-b"]
    assert np.median(np.abs(b - np.median(b))) == 0.0
    assert widths["B"]["CFD50"] == {"events": len(b), "error": "the window [5e-09, 5e-09] is empty"}
    assert abs(widths["S"]["CFD50"]["sigma"] - 50e-12) < 10e-12 and widths["S"]["CFD50"]["events"] == 100
    assert widths["S+B"]["CFD50"]["events"] == count and widths["S+B"]["CFD50"]["sigma"] > 0
