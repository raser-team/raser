"""Source-only checks with explicit dimensions, ranges and small decay counts."""

import math
import shutil
from dataclasses import replace
from pathlib import Path

import h5py
import numpy as np
import pytest
from raser.core.deposit.emission import (
    DEFAULT_EMISSION_BLOCK_DECAYS,
    EMISSION_BLOCK_DECAYS,
    GEOMETRY_TOLERANCE_UM,
    Collimator,
    EmissionBlock,
    ExitParticle,
    aggregate_emission,
    build_emission_block,
    iter_decay_rows,
    min_exit_distance,
    parse_collimator,
    read_emission,
    should_stop_electron,
    slice_replay_event,
    write_emission,
)

# Dimensions from the example in docs/cn/components/deposit.md, in um.
BORE = Collimator("G4_Cu", 3000, 500, 8000)
SOURCE = {
    "kind": "decay_source",
    "nuclides": [[38, 90], [39, 90]],
    "par_radius": 0,
    "collimator": vars(BORE),
}


def test_default_block_decays():
    assert DEFAULT_EMISSION_BLOCK_DECAYS == 200_000
    assert EMISSION_BLOCK_DECAYS == 200_000


@pytest.mark.parametrize("key", ["material", "length", "radius", "outer_side"])
def test_explicit_dimensions(key):
    assert parse_collimator(SOURCE) == BORE
    spec = dict(vars(BORE))
    del spec[key]
    with pytest.raises(ValueError):
        parse_collimator({**SOURCE, "collimator": spec})
    for value in (
        [" ", None, 1] if key == "material" else [True, 0, -1, math.nan, math.inf, "1"]
    ):
        with pytest.raises(ValueError):
            parse_collimator({**SOURCE, "collimator": {**spec, key: value}})


@pytest.mark.parametrize(
    "change",
    [
        {"par_cone": 15},
        {"particles": []},
        {"par_num": 1},
        {"nuclides": []},
        {"nuclides": [[38, 90], [38, 90]]},
        {"nuclides": [[38, 0]]},
        {"nuclides": [[39, 38]]},
        {"nuclides": [[38.0, 90]]},
        {"kind": "beam"},
        {"par_radius": -1},
        {"par_radius": math.nan},
        {"collimator": {**vars(BORE), "outer_side": 1000}},
    ],
)
def test_reject_invalid_or_mixed_sources(change):
    with pytest.raises(ValueError):
        parse_collimator({**SOURCE, **change})


def test_null_cone_clears_the_component_value():
    assert parse_collimator({**SOURCE, "par_cone": None}) == BORE
    with pytest.raises(ValueError, match="par_cone"):
        parse_collimator({**SOURCE, "par_cone": 0})


ELECTRON = ExitParticle(11, 12, -30, 0.6, 0, 0.8, 0.5, 0.0)
GAMMA = ExitParticle(22, 530, 6, 0, 0, 1, 0.0595, 67e-9)
NEUTRINOS = [ELECTRON._replace(particle=pdg) for pdg in (12, -12, 14, -14, 16, -16)]
RECORDS = [(0, []), (1, NEUTRINOS), (4, [ELECTRON, *NEUTRINOS, GAMMA]), (9, [ELECTRON])]


def sample() -> EmissionBlock:
    return build_emission_block(0, 7, 10, RECORDS)


def test_generated_count_float64_boundary(tmp_path):
    # Metadata only. No decays are simulated.
    limit = 2**31 - 1
    with pytest.raises(ValueError, match="generated_decays"):
        build_emission_block(0, 7, limit + 1, [])
    for generated in (limit - 1, limit):
        block = build_emission_block(0, 7, generated, [])
        assert block.generated == generated
    path = tmp_path / "emission.h5"
    write_emission(path, build_emission_block(0, 7, limit, []))
    assert read_emission(path).generated == limit
    with h5py.File(path, "r+") as data:
        data.attrs["decays"] = float(limit + 1)
    with pytest.raises(ValueError):
        read_emission(path)


def test_reduce_by_raw_decay():
    block = sample()
    assert (
        block.generated_fraction == 1.0 and block.decays == 10.0 and block.emitted == 2
    )
    assert block.event.tolist() == [4, 9] and block.count.tolist() == [2, 1]
    assert block.particle.tolist() == [11, 22, 11]
    assert list(iter_decay_rows(block))[0].particles == (ELECTRON, GAMMA)
    for event in (-1, 9, 10):
        with pytest.raises(ValueError):
            build_emission_block(0, 7, 10, [*RECORDS, (event, NEUTRINOS)])


INT_ATTRS = {"emitted", "block", "seed"}
FLOAT_ATTRS = {"decays", "generated_fraction"}
INT_COLUMNS = {"event", "count", "particle"}
FLOAT_COLUMNS = {"x", "y", "dx", "dy", "dz", "ekin", "t"}


@pytest.mark.parametrize("records", [RECORDS, [], [(i, [ELECTRON]) for i in range(10)]])
def test_real_hdf5_roundtrip(tmp_path, records):
    path = tmp_path / "emission.h5"
    block = build_emission_block(0, 7, 10, records)
    write_emission(path, block)
    actual = read_emission(path)
    with h5py.File(path) as file:
        assert set(file.attrs) == INT_ATTRS | FLOAT_ATTRS
        assert set(file) == INT_COLUMNS | FLOAT_COLUMNS
        for key in file.attrs:
            assert file.attrs[key].dtype == (
                np.int64 if key in INT_ATTRS else np.float64
            )
            assert getattr(actual, key) == getattr(block, key)
        for key in file:
            assert file[key].dtype == (np.int64 if key in INT_COLUMNS else np.float64)
            assert file[key].shape == (
                block.emitted if key in ("event", "count") else int(block.count.sum()),
            )
            np.testing.assert_array_equal(
                getattr(actual, key), getattr(block, key), strict=True
            )


@pytest.mark.parametrize(
    "key", sorted(INT_ATTRS | FLOAT_ATTRS | INT_COLUMNS | FLOAT_COLUMNS)
)
def test_no_optional_fields(tmp_path, key):
    path = tmp_path / "emission.h5"
    write_emission(path, sample())
    original = path.read_bytes()
    copy = shutil.copyfile(path, tmp_path / "copy.h5")
    with h5py.File(copy, "r+") as file:
        target = file.attrs if key in file.attrs else file
        del target[key]
    with pytest.raises(ValueError):
        read_emission(copy)
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "key,bad",
    [
        ("decays", math.nan),
        ("decays", 10.1),
        ("generated_fraction", 0.0),
        ("generated_fraction", 0.6),
        ("seed", 0),
        ("block", -1),
        ("emitted", 3),
        ("block", np.int32(0)),
        ("generated_fraction", np.float32(1.0)),
        ("emitted", np.array([2])),
        ("event", [4, 4]),
        ("event", [4, 10]),
        ("event", [-1, 4]),
        ("event", [9, 4]),
        ("count", [1, 1]),
        ("count", [0, 3]),
        ("count", [4, -1]),
        ("count", [2**63 - 1, 4]),
        ("particle", [11, -12, 11]),
        ("x", [math.nan, 0.0, 0.0]),
        ("y", [math.inf, 0.0, 0.0]),
        ("t", [0.0, -1.0, 0.0]),
        ("ekin", [-0.1, 0.0, 0.0]),
        ("dz", [0.8, -1.0, 0.8]),
        ("dz", [0.8, 1.0 + 2e-12, 0.8]),
        ("dx", [0.6, 0.0]),
        ("dy", np.zeros((3, 1))),
        ("x", np.zeros(3, dtype=np.float32)),
        ("event", np.array([4, 9], dtype=np.int32)),
    ],
)
def test_both_ends_reject_corruption_without_changing_original(
    tmp_path: Path, key, bad
):
    path = tmp_path / "emission.h5"
    block = sample()
    write_emission(path, block)
    original = path.read_bytes()
    copy = shutil.copyfile(path, tmp_path / "copy.h5")
    with h5py.File(copy, "r+") as file:
        if key in file.attrs:
            file.attrs[key] = bad
        else:
            del file[key]
            bad = np.asarray(bad)
            file.create_dataset(key, data=bad)
    with pytest.raises(ValueError):
        read_emission(copy)
    with pytest.raises(ValueError):
        write_emission(path, replace(block, **{key: bad}))
    assert path.read_bytes() == original


def test_cross_block_replay_and_normalization(tmp_path):
    blocks = [
        sample(),
        build_emission_block(1, 8, 10, []),
        build_emission_block(
            2, 9, 20, [(0, [GAMMA]), (4, [ELECTRON]), (11, [GAMMA, ELECTRON])]
        ),
        build_emission_block(3, 10, 10, RECORDS),
    ]
    for block in blocks:
        write_emission(tmp_path / f"{block.block}.h5", block)
    read = [read_emission(tmp_path / f"{i}.h5") for i in range(4)]
    continuous = [row for b in read for row in iter_decay_rows(b)]
    assert [(row.block, row.event) for row in continuous] == [
        (0, 4),
        (0, 9),
        (2, 0),
        (2, 4),
        (2, 11),
        (3, 4),
        (3, 9),
    ]
    for start in (0, 1, 2, 3, 4, 5, 6):
        assert [slice_replay_event(read, i) for i in range(start, 7)] == continuous[
            start:
        ]
    assert slice_replay_event(read, 4).particles == (GAMMA, ELECTRON)
    with pytest.raises(IndexError):
        slice_replay_event(read, 7)
    with pytest.raises(ValueError):
        slice_replay_event(read, -1)
    with pytest.raises(ValueError):
        slice_replay_event([read[0], read[0]], 2)

    result = aggregate_emission(read, [2, 0, 1, 0], 1, n_nuclides=2, activity_bq=3.7e7)
    eps = 5 / (10 + 10 + 20)
    assert result["blocks_used"] == [0, 1, 2] and result["generated_events"] == 3
    assert result["sum_emitted"] == 5 and result["sum_decays"] == pytest.approx(
        10 + 10 + 20
    )
    assert result["emission_probability"] == pytest.approx(eps)
    assert result["recorded_per_full_decay"] == pytest.approx(eps / 3)
    assert result["emission_rate_hz"] == pytest.approx(2 * 3.7e7 * eps)
    assert aggregate_emission(read[:2], [2, None], 1)["sum_decays"] == 10.0
    empty = aggregate_emission([replace(read[1], block=0)], [0], 0)
    assert empty["recorded_per_full_decay"] == empty["emission_probability"] == 0.0
    for rows in ([3, 0, 0, 0], [1, 0, 1, 0], [2, 0, 1], [2, 0, -1, 0]):
        with pytest.raises(ValueError):
            aggregate_emission(read, rows, 1)


def test_finite_square_escape():
    ray = (0.96, 0, 0.28)
    origin = (2490, 0, -3000)
    point = tuple(x + 1200 * d for x, d in zip(origin, ray))
    assert point == (3642, 0, -2664)
    assert min(math.hypot(*point[:2]) - BORE.radius, -point[2]) == 2664 > 600
    for side in [point, (-3642, 0, -2664), (0, 3642, -2664), (0, -3642, -2664)]:
        assert min_exit_distance(side, BORE) == 358
        assert not should_stop_electron(side, 600, BORE)
        assert not should_stop_electron(side, 358, BORE)
        assert should_stop_electron(side, math.nextafter(358, 0), BORE)


@pytest.mark.parametrize(
    "point",
    [
        lambda d: (500 - d, 0, -200),
        lambda d: (1000, 0, d),
        lambda d: (1000, 0, -3000 - d),
        lambda d: (4000 + d, 0, -200),
        lambda d: (0, -4000 - d, -200),
    ],
)
def test_navigation_tolerance_never_stops_an_electron(point):
    assert GEOMETRY_TOLERANCE_UM == 1e-5
    for distance in (1e-9, GEOMETRY_TOLERANCE_UM):
        assert min_exit_distance(point(distance), BORE) == 0.0
        assert not should_stop_electron(point(distance), 0.0, BORE)
    with pytest.raises(ValueError, match="material"):
        min_exit_distance(point(2 * GEOMETRY_TOLERANCE_UM), BORE)
