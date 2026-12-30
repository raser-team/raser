"""One job seed fixes the draws of every generator."""

from __future__ import annotations

import math

import numpy as np
import pytest

from raser.supports import seeding


@pytest.fixture(autouse=True)
def _reset_seeding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seeding, "_job_seed", None)
    seeding._streams.clear()


def _draws() -> tuple[float, float]:
    return (
        seeding.stream("amplifier").Rndm(),
        seeding.stream("toy_mip").Landau(0.0, 1.0),
    )


def test_one_seed_fixes_the_stream_draws() -> None:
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
        seeding.stream("drift").Rndm()

    assert seeding.derive_seed(5, "drift", "electron") == expected


def test_an_event_and_a_subprocess_seed_are_positive_and_apart() -> None:
    ev = seeding.event_seed(9, 3)
    assert 1 <= ev <= seeding.SEED_MODULUS
    assert seeding.SEED_MODULUS == seeding.MAX_INT64
    assert seeding.event_seed(np.int64(9), np.int32(3)) == ev
    assert len({seeding.event_seed(9, k) for k in range(20)}) == 20
    assert seeding.event_seed(9, 3) != seeding.event_seed(10, 3)

    # regression for the 31-bit birthday collisions reported on seed 17
    assert seeding.event_seed(17, 16346) != seeding.event_seed(17, 99276)
    assert seeding.subprocess_seed(
        seeding.event_seed(17, 16346), "drift", "electron"
    ) != seeding.subprocess_seed(seeding.event_seed(17, 99276), "drift", "electron")
    assert seeding.subprocess_seed(
        seeding.event_seed(17, 694), "gain_drift", "electron"
    ) != seeding.subprocess_seed(seeding.event_seed(17, 1546), "trap", "electron")

    tags = ("drift", "electron")
    assert 1 <= seeding.subprocess_seed(ev, *tags) <= seeding.SEED_MODULUS
    assert seeding.subprocess_seed(ev, *tags) == seeding.subprocess_seed(
        np.int64(ev), *tags
    )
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


def test_batch_preserves_signed_parts_limb_counts_and_utf8_tags() -> None:
    ids = np.array(
        [2**32, 0, -1, 1, 2**32 - 1, -(2**32), seeding.MAX_INT64, -(2**63), 0]
    )
    for seed in (1, 2**32, seeding.MAX_INT64):
        np.testing.assert_array_equal(
            seeding._event_seeds(seed, ids),
            [seeding.derive_seed(seed, "event", i) for i in ids],
        )
    seeds = np.array(
        [2**64 - 1, 1, 2**32, 2**32 - 1, seeding.MAX_INT64], dtype=np.uint64
    )
    tags = ("电子", -3, "", 0, 2**65)
    np.testing.assert_array_equal(
        seeding._subprocess_seeds(seeds, *tags),
        [seeding.derive_seed(seed, *tags) for seed in seeds],
    )


def test_batch_matches_each_collimator_seed() -> None:
    seed = 1919443568
    ids = np.arange(10_000)
    expected = [seeding.event_seed(seed, i) for i in ids]
    events = seeding._event_seeds(seed, ids)
    assert events.dtype == np.int64
    np.testing.assert_array_equal(events, expected)
    for tag in ("geant4_primary", "geant4_transport"):
        actual = seeding._subprocess_seeds(events, tag)
        assert actual.dtype == np.int64
        np.testing.assert_array_equal(
            actual, [seeding.subprocess_seed(ev, tag) for ev in expected]
        )


def test_batch_validates_seeds_ids_and_tags_even_for_empty_arrays() -> None:
    empty = np.array([], dtype=np.int64)
    assert seeding._event_seeds(1, empty).shape == (0,)
    assert seeding._subprocess_seeds(empty, "tag").shape == (0,)
    for values in (np.array([True]), np.array([1.5]), np.array(["1"]), np.array([[1]])):
        with pytest.raises(ValueError, match="event_ids"):
            seeding._event_seeds(1, values)
        with pytest.raises(ValueError, match="positive integer"):
            seeding._subprocess_seeds(values, "tag")
    for seed in (True, 0, -1):
        with pytest.raises(ValueError, match="positive integer"):
            seeding._event_seeds(seed, empty)
        with pytest.raises(ValueError, match="positive integer"):
            seeding._subprocess_seeds(np.array([seed]), "tag")
    with pytest.raises(ValueError, match="tag"):
        seeding._subprocess_seeds(empty)
    with pytest.raises(ValueError, match="integer or string"):
        seeding._subprocess_seeds(empty, True)


def test_a_generator_is_seeded_by_a_positive_integer() -> None:
    assert seeding.current_seed() is None
    seeding.seed_generators(17)
    assert seeding.current_seed() == 17
    assert isinstance(seeding.generator_for_seed(None), seeding.SeededGenerator)
    assert seeding.generator_for_seed(5).Rndm() == seeding.generator_for_seed(5).Rndm()
    # 63-bit seeds above the 32-bit TRandom3 ceiling are distinct and reproducible
    high = (1 << 40) + 5
    assert (
        seeding.generator_for_seed(high).Rndm()
        == seeding.generator_for_seed(high).Rndm()
    )
    assert (
        seeding.generator_for_seed(high).Rndm() != seeding.generator_for_seed(5).Rndm()
    )
    assert seeding.generator_for_seed(high).Gaus(
        0.0, 1.0
    ) == seeding.generator_for_seed(high).Gaus(0.0, 1.0)
    assert seeding.generator_for_seed(high).Binomial(
        100, 0.3
    ) == seeding.generator_for_seed(high).Binomial(100, 0.3)
    bad_seeds: tuple[object, ...] = (0, -1, True, np.bool_(True))
    for bad_seed in bad_seeds:
        with pytest.raises(ValueError, match="positive integer"):
            seeding.generator_for_seed(bad_seed)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="positive integer"):
            seeding.seed_generators(bad_seed)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="at most"):
        seeding.generator_for_seed(2**63)
    with pytest.raises(ValueError, match="at most"):
        seeding.seed_generators(2**32)
    with pytest.raises(ValueError, match="at most"):
        seeding.as_positive_seed(2**63, max_value=seeding.MAX_INT64)


# quantiles of the standard Landau, ROOT.Math.landau_quantile(q, 1) of ROOT 6.34
ROOT_LANDAU_QUANTILES = {
    0.01: -2.1049,
    0.1: -1.0923,
    0.25: -0.2046,
    0.5: 1.3558,
    0.75: 4.4584,
    0.9: 11.6493,
}


def test_landau_draws_follow_the_quantiles_of_root_landau() -> None:
    mpv, sigma = 0.1, 0.002
    batch = seeding.generator_for_seed(3).Landau(mpv, sigma, size=200_000)
    generator = seeding.generator_for_seed(4)
    single = np.array([generator.Landau(mpv, sigma) for _ in range(20_000)])

    for draws, tolerance in ((batch, 0.03), (single, 0.08)):
        standard = (draws - mpv) / sigma
        for quantile, expected in ROOT_LANDAU_QUANTILES.items():
            assert np.quantile(standard, quantile) == pytest.approx(
                expected, abs=tolerance * max(1.0, abs(expected))
            )


def test_landau_draws_repeat_with_the_seed_and_vanish_without_width() -> None:
    same = seeding.generator_for_seed(8).Landau(1.0, 0.1, size=5)
    assert np.array_equal(same, seeding.generator_for_seed(8).Landau(1.0, 0.1, size=5))
    assert not np.array_equal(
        same, seeding.generator_for_seed(9).Landau(1.0, 0.1, size=5)
    )
    one = seeding.generator_for_seed(8).Landau(1.0, 0.1)
    assert isinstance(one, float) and math.isfinite(one)
    assert seeding.generator_for_seed(8).Landau(1.0, 0.0) == 0.0
    assert np.array_equal(
        seeding.generator_for_seed(8).Landau(1.0, -1.0, size=3), np.zeros(3)
    )


def test_pure_hdf5_and_seeding_imports_do_not_require_root(tmp_path) -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    source_root = Path(__file__).resolve().parents[2] / "src"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(source_root), *filter(None, [env.get("PYTHONPATH")])]
    )
    script = """
import sys
from pathlib import Path
import numpy as np

sys.modules["ROOT"] = None
import raser.supports.seeding as seeding
from raser.core.deposit.deposits import Deposits, EventDeposits, read_deposits, write_deposits
from raser.core.deposit import ionization, mip_track, simulate_deposits
from raser.core.current.currents import EventCurrents, append_currents, read_currents
from raser.core.current import diffusion, drift, trapping
import raser.core.readout.job
import raser.stages.analysis
from raser.core.current import draw, draw_drift_path
from raser.core.deposit import laser
from raser.core.field import devsim_draw

root = Path(sys.argv[1])
ev_seed = seeding.event_seed(17, 7)
g = seeding.generator_for_seed(seeding.subprocess_seed(ev_seed, "drift", "electron"))
_ = (g.Rndm(), g.Uniform(-1.0, 1.0), g.Gaus(0.0, 1.0), g.Binomial(10, 0.5), g.Integer(5))
assert isinstance(g.Landau(1.0, 0.1), float)
seeding.seed_generators(5)
assert seeding.stream("toy_mip").Landau(1.0, 0.1, size=3).shape == (3,)

dep_path = root / "deposit.h5"
dep = Deposits(
    1, {}, "all", None,
    [EventDeposits(7, ["Device"], [1.0], [2.0], [3.0], [0.0], [0.01], pairs=[100.0], event_seed=ev_seed)],
    seed=17,
)
write_deposits(str(dep_path), dep)
dep_back = read_deposits(str(dep_path))
assert dep_back.seed == 17 and dep_back.events[0].event_seed == ev_seed

cur_path = root / "current.h5"
append_currents(
    str(cur_path), ["top"], 5.0e-12,
    EventCurrents(7, 0.0, np.ones((1, 4)), np.array([1.0e-15]), 100.0, event_seed=ev_seed),
    seed=17,
)
cur_back = read_currents(str(cur_path))
assert cur_back.seed == 17 and cur_back.events[0].event_seed == ev_seed
print("OK", ev_seed)
"""
    done = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip().startswith("OK ")
