"""Draws of one module stay the same when other generators are consumed."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest

from raser.supports import seeding
from raser.core.current.drift import drift


def _drift() -> object:
    sensor = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0, temperature=300.0)
    field = SimpleNamespace(
        get_e_field=lambda x, y, z: (0.0, 0.0, 1.0e4),
        get_doping=lambda x, y, z: 0.0,
        get_conductive=lambda x, y, z: False,
    )
    path, _ = drift(
        50.0, 50.0, 25.0, 0.0, 1.0, sensor, field, lambda *_: 1000.0, 1.0e-12, 100e-9
    )
    return path[1].tolist()


@pytest.mark.parametrize("draw", [_drift])
def test_module_draws_follow_the_seed_and_ignore_other_generators(
    draw: Callable[[], object],
) -> None:
    seeding.seed_generators(11)
    expected = draw()

    seeding.seed_generators(12)
    other = draw()

    seeding.seed_generators(11)
    for _ in range(50):
        seeding.stream("amplifier").Rndm()

    assert draw() == expected
    assert other != expected
