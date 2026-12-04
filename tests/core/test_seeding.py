"""One job seed fixes the draws of every generator."""

from __future__ import annotations

import random

import numpy as np
import pytest
import ROOT

from raser.core import seeding


@pytest.fixture(autouse=True)
def _reset_seeding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seeding, "_job_seed", None)
    seeding._streams.clear()


def _draws() -> tuple[float, float, float]:
    return (
        random.random(),
        ROOT.gRandom.Rndm(),
        seeding.stream("amplifier").Rndm(),
    )


def test_one_seed_fixes_python_root_and_stream_draws() -> None:
    seeding.seed_generators(11)
    first = _draws()
    seeding.seed_generators(12)
    other = _draws()
    seeding.seed_generators(11)

    assert _draws() == first
    assert all(a != b for a, b in zip(first, other))


def test_a_stream_is_untouched_by_draws_from_the_other_generators() -> None:
    seeding.seed_generators(11)
    expected = seeding.stream("amplifier").Rndm()

    seeding.seed_generators(11)
    for _ in range(100):
        ROOT.gRandom.Rndm()
        seeding.stream("interaction").Rndm()

    assert seeding.stream("amplifier").Rndm() == expected


PARTS = (
    (7,),
    (7, ""),
    (7, "中文"),
    (7, "event"),
    (7, "event", 0),
    (7, "event", -3),
    (7, "a"),
    (7, 0),
    (7, 0, 0),
    (-7,),
    (7, "event", 0, "x"),
    (0, 1),
    (2**32,),
    (2, "event"),
)


def test_derived_seeds_are_positive_and_repeat() -> None:
    first = [seeding.derive_seed(*parts) for parts in PARTS]
    second = [seeding.derive_seed(*parts) for parts in PARTS]

    assert first == second
    assert all(1 <= seed <= seeding.SEED_MODULUS for seed in first)
    # the parts are told apart: their order, sign, number and string
    assert len(set(first)) == len(PARTS)


def test_derived_seeds_do_not_depend_on_the_generators() -> None:
    expected = seeding.derive_seed(5, "drift", "electron")

    seeding.seed_generators(12)
    for _ in range(100):
        random.random()
        ROOT.gRandom.Rndm()
        seeding.stream("drift").Rndm()

    assert seeding.derive_seed(5, "drift", "electron") == expected


def test_an_event_and_a_subprocess_seed_are_positive_and_apart() -> None:
    ev = seeding.event_seed(9, 3)
    assert 1 <= ev <= seeding.SEED_MODULUS
    assert seeding.event_seed(np.int64(9), np.int32(3)) == ev
    assert len({seeding.event_seed(9, k) for k in range(20)}) == 20
    assert seeding.event_seed(9, 3) != seeding.event_seed(10, 3)

    tags = ("drift", "electron")
    assert 1 <= seeding.subprocess_seed(ev, *tags) <= seeding.SEED_MODULUS
    assert seeding.subprocess_seed(ev, *tags) == seeding.subprocess_seed(np.int64(ev), *tags)
    assert seeding.subprocess_seed(ev, "drift", "electron") != seeding.subprocess_seed(
        ev, "trap", "electron"
    )
    assert seeding.subprocess_seed(ev, "drift", "electron") != seeding.subprocess_seed(
        ev, "drift", "hole"
    )


@pytest.mark.parametrize("part", [True, False, np.bool_(True), 1.5, [], None])
def test_a_seed_part_is_an_integer_or_a_string(part: object) -> None:
    with pytest.raises(ValueError, match="integer or string"):
        seeding.derive_seed(part)  # type: ignore[arg-type]


def test_deriving_needs_parts_and_a_positive_event() -> None:
    with pytest.raises(ValueError, match="part"):
        seeding.derive_seed()
    bad_seeds: tuple[object, ...] = (0, -1, True, 1.5)
    for bad_seed in bad_seeds:
        with pytest.raises(ValueError, match="positive integer"):
            seeding.event_seed(bad_seed, 0)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="positive integer"):
            seeding.subprocess_seed(bad_seed, "x")  # type: ignore[arg-type]
    bad_events: tuple[object, ...] = (True, 1.5, "0")
    for bad_event in bad_events:
        with pytest.raises(ValueError, match="event_id"):
            seeding.event_seed(9, bad_event)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="tag"):
        seeding.subprocess_seed(9)


def test_a_generator_is_seeded_by_a_positive_integer() -> None:
    assert seeding.current_seed() is None
    seeding.seed_generators(17)
    assert seeding.current_seed() == 17
    assert isinstance(seeding.generator_for_seed(None), ROOT.TRandom3)
    assert seeding.generator_for_seed(5).Rndm() == seeding.generator_for_seed(5).Rndm()
    bad_seeds: tuple[object, ...] = (0, -1, True, np.bool_(True))
    for bad_seed in bad_seeds:
        with pytest.raises(ValueError, match="positive integer"):
            seeding.generator_for_seed(bad_seed)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="positive integer"):
            seeding.seed_generators(bad_seed)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="at most"):
        seeding.generator_for_seed(2**32)
    with pytest.raises(ValueError, match="at most"):
        seeding.seed_generators(2**32)
    with pytest.raises(ValueError, match="at most"):
        seeding.as_positive_seed(2**63, max_value=seeding.MAX_INT64)
