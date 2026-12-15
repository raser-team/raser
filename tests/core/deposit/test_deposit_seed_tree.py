"""A deposit event draws from its own seed, and keeps that seed in the file."""

from __future__ import annotations

from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from raser.supports import seeding
from raser.core.deposit import ionization
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import joined
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.deposits import write_deposits
from raser.core.deposit.simulate_deposits import simulate_deposits
from raser.core.deposit.simulate_deposits import write_simulated_deposits
from raser.supports.seeding import event_seed


@pytest.fixture(autouse=True)
def _reset_seeding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seeding, "_job_seed", None)
    seeding._streams.clear()

DEVICE = {
    "Device": SimpleNamespace(
        l_x=100.0, l_y=100.0, l_z=300.0, material="Si", direct_edep=False
    )
}
SOURCE = {"kind": "toy_mip", "landau_sampling": True}
WINDOWS = {"Device": (None, None)}
SEED = 31


def _totals(deposits: Deposits) -> list[float]:
    return [sum(event.e) for event in deposits.events]


def test_a_deposit_file_keeps_the_plain_event_seeds(tmp_path) -> None:
    full = simulate_deposits(
        DEVICE, SOURCE, None, None, SEED, WINDOWS, "all", None, True, generated=12,
        generated_limit=10_000_000,
    )
    totals = _totals(full)
    # the energy window keeps the tracks that lost more than the median
    edep_min = sorted(totals)[len(totals) // 2]
    path = tmp_path / "deposit.h5"

    write_simulated_deposits(
        path, DEVICE, SOURCE, None, None, SEED, {"Device": (edep_min, None)}, "all", None,
        True, generated=12, generated_limit=10_000_000,
    )
    filtered = read_deposits(path)

    assert 0 < len(filtered.events) < len(full.events)
    with h5py.File(path, "r") as file:
        assert int(file.attrs["seed"]) == SEED
        assert isinstance(file.attrs["seed"], np.integer)
        assert file["event_seed"].dtype == np.dtype("int64")
        assert file["event_seed"][()].tolist() == [
            event_seed(SEED, event.event) for event in filtered.events
        ]
    assert filtered.seed == SEED
    assert [event.event_seed for event in filtered.events] == [
        event_seed(SEED, event.event) for event in filtered.events
    ]


def test_an_event_keeps_its_track_and_pairs_whatever_else_is_recorded(tmp_path) -> None:
    everything = simulate_deposits(
        DEVICE, SOURCE, None, None, SEED, WINDOWS, "all", None, True, generated=12,
        generated_limit=10_000_000,
    )
    edep_min = sorted(_totals(everything))[len(everything.events) // 2]
    path = tmp_path / "deposit.h5"
    write_simulated_deposits(
        path, DEVICE, SOURCE, None, None, SEED, {"Device": (edep_min, None)}, "all", None,
        True, generated=12, generated_limit=10_000_000,
    )

    kept = read_deposits(path).events
    original = {event.event: event for event in everything.events}
    assert kept
    for event in kept:
        assert event.e == original[event.event].e
        assert event.z == original[event.event].z
        assert event.pairs == original[event.event].pairs

    # the advanced user takes the plain seed of the event from the file
    assert seeding.current_seed() is None
    with h5py.File(path, "r") as file:
        ev_seed = int(file["event_seed"][0])
    first = kept[0]
    assert ev_seed == event_seed(SEED, first.event)
    pairs, _ = ionization.ionized_pairs(first, "Si", fano=True, seed=ev_seed)

    assert pairs == first.pairs


def test_another_event_or_job_seed_draws_another_ionization() -> None:
    event = EventDeposits(
        3,
        ["Device"] * 4,
        [10.0, 20.0, 30.0, 40.0],
        [50.0] * 4,
        [100.0, 150.0, 200.0, 250.0],
        [0.0] * 4,
        [0.036, 0.084, 0.131, 0.045],
    )

    first, _ = ionization.ionized_pairs(event, "Si", seed=event_seed(31, 3))
    first_again, _ = ionization.ionized_pairs(event, "Si", seed=event_seed(31, 3))
    other_event, _ = ionization.ionized_pairs(event, "Si", seed=event_seed(31, 4))
    other_job, _ = ionization.ionized_pairs(event, "Si", seed=event_seed(32, 3))

    assert first == first_again
    assert first != other_event
    assert first != other_job


def test_without_fano_no_generator_is_asked(monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("fano=False must not draw")

    monkeypatch.setattr(ionization, "generator_for_seed", refuse)
    monkeypatch.setattr(ionization, "stream", refuse)
    event = EventDeposits(
        3, ["Device"], [10.0], [50.0], [100.0], [0.0], [0.036]
    )

    pairs, positions = ionization.ionized_pairs(event, "Si", fano=False, seed=event_seed(31, 3))

    assert pairs == [0.036e6 / 3.6]
    assert positions == [[10.0, 50.0, 100.0, 0.0]]


def test_a_file_without_seeds_still_reads(tmp_path) -> None:
    deposits = Deposits(
        1,
        {},
        "any",
        None,
        [
            EventDeposits(
                0,
                ["Device"],
                [10.0],
                [50.0],
                [100.0],
                [0.0],
                [0.036],
                pairs=[10000.0],
            )
        ],
    )
    path = tmp_path / "legacy.h5"
    write_deposits(path, deposits)

    with h5py.File(path, "r") as file:
        assert "seed" not in file.attrs
        assert "event_seed" not in file
    read = read_deposits(path)
    assert read == deposits
    assert read.seed is None and read.events[0].event_seed is None


def test_write_deposits_refuses_bad_or_unpaired_seeds_without_clobbering(tmp_path) -> None:
    ev0 = EventDeposits(0, ["Device"], [10.0], [50.0], [100.0], [0.0], [0.036], pairs=[10000.0])
    ev1 = EventDeposits(
        1, ["Device"], [10.0], [50.0], [100.0], [0.0], [0.036], pairs=[10000.0],
        event_seed=event_seed(SEED, 1),
    )
    ev_overflow = EventDeposits(
        1, ["Device"], [10.0], [50.0], [100.0], [0.0], [0.036], pairs=[10000.0],
        event_seed=2**63,
    )
    ev_zero = EventDeposits(
        1, ["Device"], [10.0], [50.0], [100.0], [0.0], [0.036], pairs=[10000.0],
        event_seed=0,
    )
    path = tmp_path / "existing.h5"
    write_deposits(path, Deposits(1, {}, "any", None, [ev0]))
    before = path.read_bytes()

    for bad in (
        Deposits(2, {}, "any", None, [ev0, ev1], seed=SEED),
        Deposits(2, {}, "any", None, [ev0, ev1], seed=None),
        Deposits(1, {}, "any", None, [ev0], seed=SEED),
        Deposits(1, {}, "any", None, [ev1], seed=2**63),
        Deposits(1, {}, "any", None, [ev_overflow], seed=None),
        Deposits(1, {}, "any", None, [ev_zero], seed=None),
    ):
        with pytest.raises(ValueError):
            write_deposits(path, bad)
        assert path.read_bytes() == before


def test_joined_keeps_matching_event_seed_and_refuses_conflicting_ones() -> None:
    a = EventDeposits(3, ["ref"], [1.0], [2.0], [3.0], [0.0], [0.01], event_seed=111)
    b_same = EventDeposits(3, ["dut"], [4.0], [5.0], [6.0], [0.0], [0.02], event_seed=111)
    b_diff = EventDeposits(3, ["dut"], [4.0], [5.0], [6.0], [0.0], [0.02], event_seed=222)
    b_none = EventDeposits(3, ["dut"], [4.0], [5.0], [6.0], [0.0], [0.02], event_seed=None)

    merged = joined([[a], [b_same]])
    assert len(merged) == 1 and merged[0].event_seed == 111

    with pytest.raises(ValueError, match="conflicting event_seed"):
        joined([[EventDeposits(3, ["ref"], [1.0], [2.0], [3.0], [0.0], [0.01], event_seed=111)], [b_diff]])
    with pytest.raises(ValueError, match="conflicting event_seed"):
        joined([[EventDeposits(3, ["ref"], [1.0], [2.0], [3.0], [0.0], [0.01], event_seed=111)], [b_none]])


def test_toy_mip_single_event_replays_by_start_event_and_plain_event_seed(tmp_path) -> None:
    batch_path = tmp_path / "batch.h5"
    written = write_simulated_deposits(
        batch_path, DEVICE, SOURCE, None, None, SEED, WINDOWS, "all", None, True, generated=12,
        generated_limit=10_000_000,
    )
    assert written == 12
    full = read_deposits(batch_path)
    target = full.events[7]
    assert target.event == 7 and target.event_seed == event_seed(SEED, 7)

    by_offset = simulate_deposits(
        DEVICE, SOURCE, None, None, SEED, WINDOWS, "all", None, True,
        generated=1, start_event=7, generated_limit=10_000_000,
    )
    assert by_offset.generated_events == 1
    assert by_offset.seed == SEED
    assert by_offset.events == [target]

    # plain event_seed replays bit-for-bit even with a different residual job seed,
    # both in memory and through write_simulated_deposits -> HDF5 -> read_deposits
    seeding.seed_generators(999)
    by_plain_seed = simulate_deposits(
        DEVICE, SOURCE, None, None, 0, WINDOWS, "all", None, True,
        generated=1, start_event=7, event_seed=target.event_seed, generated_limit=10_000_000,
    )
    assert by_plain_seed.generated_events == 1
    assert by_plain_seed.seed is None
    assert by_plain_seed.events == [target]

    replay_path = tmp_path / "plain-replay.h5"
    seeding.seed_generators(999)
    assert (
        write_simulated_deposits(
            replay_path, DEVICE, SOURCE, None, None, 0, WINDOWS, "all", None, True,
            generated=1, start_event=target.event, event_seed=target.event_seed, generated_limit=10_000_000,
        )
        == 1
    )
    with h5py.File(replay_path, "r") as file:
        assert "seed" not in file.attrs
        assert file["event_seed"].dtype == np.dtype("int64")
        assert file["event_seed"][()].tolist() == [target.event_seed]
    replayed = read_deposits(replay_path)
    assert replayed.generated_events == 1
    assert replayed.seed is None
    assert replayed.events == [target]

    with pytest.raises(ValueError, match="at most"):
        simulate_deposits(DEVICE, SOURCE, None, None, 2**63, WINDOWS, "all", None, True, generated=1, generated_limit=10_000_000)
    with pytest.raises(ValueError, match="single generated event"):
        simulate_deposits(
            DEVICE, SOURCE, None, None, 0, WINDOWS, "all", None, True,
            generated=2, event_seed=target.event_seed, generated_limit=10_000_000,
        )
    with pytest.raises(ValueError, match="does not match"):
        simulate_deposits(
            DEVICE, SOURCE, None, None, SEED, WINDOWS, "all", None, True,
            generated=1, start_event=6, event_seed=target.event_seed, generated_limit=10_000_000,
        )
    with pytest.raises(ValueError, match="start_event"):
        simulate_deposits(
            DEVICE, SOURCE, None, None, SEED, WINDOWS, "all", None, True,
            generated=1, start_event=-1, generated_limit=10_000_000,
        )
