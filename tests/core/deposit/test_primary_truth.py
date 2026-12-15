"""Primary launch truth is independent of the steps left in each device."""

import math
from dataclasses import replace

import h5py
import numpy as np
import pytest

from raser.core.deposit.along_beam import (
    project_primaries,
    project_primary,
    single_primary_slope,
)
from raser.core.deposit.deposits import (
    Deposits,
    EventDeposits,
    joined,
    read_deposits,
    write_deposits,
)
from raser.core.deposit.laser import laser_deposits
from raser.core.deposit.simulate_deposits import DEVICE_ALONE, layout_of
from raser.core.device.build_device import Detector
from raser.lifecycle.slices import Ended
from raser.stages.deposit import deposits
from raser.supports.components import load_component, read_g4setup
from raser.supports.paths import PACKAGES_ROOT, project_root_context

DIRECTIONS = ("primary_dx", "primary_dy", "primary_dz")
FIELDS = ("primary_count", *DIRECTIONS, "primary_track_id")
Z = (0.0, 0.0, 1.0)
REST = (math.nan,) * 3


def _event(*directions, number=1):
    return EventDeposits(
        number,
        ["Device"],
        [1.0],
        [2.0],
        [3.0],
        [0.0],
        [0.0036],
        [1000.0],
        primary_count=len(directions),
        primary_track_id=list(range(1, len(directions) + 1)),
        primary_dx=[d[0] for d in directions],
        primary_dy=[d[1] for d in directions],
        primary_dz=[d[2] for d in directions],
    )


def _batch(*events):
    return Deposits(len(events), {}, "any", None, list(events))


def _old():
    return EventDeposits(1, ["Device"], [1.0], [2.0], [3.0], [0.0], [0.0036], [1000.0])


@pytest.fixture
def slot():
    return layout_of({"Device": Detector("HPK-Si-PiN")}, None).slot("Device")


def test_primary_offsets_are_independent_of_steps(tmp_path, slot):
    path = str(tmp_path / "deposit.h5")
    batch = _batch(_event(Z, REST), _event(number=2), _event((0.6, 0, -0.8), number=5))
    write_deposits(path, batch)
    with h5py.File(path) as f:
        for name in FIELDS:
            assert f[name].dtype == ("float64" if name in DIRECTIONS else "int64")
        assert f["primary_count"][:].tolist() == [2, 0, 1]
        assert f["primary_track_id"][:].tolist() == [1, 2, 1]
        np.testing.assert_array_equal(f["primary_dx"][:], [0, np.nan, 0.6])
    first, empty, last = read_deposits(path).events
    projections = project_primaries(slot, first)
    assert projections is not None
    assert [(p.track_id, p.status) for p in projections] == [
        (1, "ok"),
        (2, "directionless"),
    ]
    assert (
        projections[1].slope_x
        is projections[1].slope_y
        is projections[1].forward
        is None
    )
    with pytest.raises(ValueError, match="multi_primary"):
        single_primary_slope(slot, first)
    assert project_primaries(slot, empty) == ()
    x, y, forward, local = single_primary_slope(slot, last)
    assert (x, y) == pytest.approx((-0.75, 0)) and forward is False
    assert local == (0.6, 0, -0.8)


def test_legacy_and_zero_record_files(tmp_path, slot):
    path = str(tmp_path / "deposit.h5")
    for batch in (_batch(_old()), _batch()):
        write_deposits(path, batch)
        assert read_deposits(path) == batch
        with h5py.File(path) as file:
            assert not set(FIELDS).intersection(file)
    assert project_primaries(slot, _old()) is None
    for event in (None, _old(), _event()):
        with pytest.raises(ValueError, match="missing"):
            single_primary_slope(slot, event)
    with pytest.raises(ValueError, match="directionless"):
        single_primary_slope(slot, _event(REST))


@pytest.mark.parametrize("z", [0.0, -1e-12, 1e-12])
def test_grazing_is_not_divided_by_z(slot, z):
    direction = (1.0, 0.0, z)
    result = project_primary(slot, direction, 4)
    assert result.status == "grazing" and result.track_id == 4
    assert result.local_direction == direction
    assert result.slope_x is result.slope_y is result.forward is None
    with pytest.raises(ValueError, match="grazing"):
        single_primary_slope(slot, _event(direction))
    assert project_primary(slot, (1.0, 0.0, math.nextafter(1e-12, 1))).status == "ok"


@pytest.mark.parametrize(
    "direction",
    [
        (math.nan, 0, 1),
        (math.inf, 0, 1),
        (0, -math.inf, 1),
        (0, 0, 0),
        (0, 0, 1 + 1.1e-9),
        (False, 0, 1),
        (0, [0], 1),
    ],
)
def test_bad_direction_rejected_by_event_and_projection(slot, direction):
    with pytest.raises(ValueError, match="primary"):
        _event(direction)
    with pytest.raises(ValueError, match="primary"):
        project_primary(slot, direction)


@pytest.mark.parametrize("name", FIELDS)
def test_incomplete_columns_rejected_before_replacement_and_on_read(tmp_path, name):
    path = tmp_path / "deposit.h5"
    batch = _batch(_event(Z))
    write_deposits(str(path), batch)
    original = path.read_bytes()
    if name == "primary_track_id":
        for field in FIELDS[:-1]:
            setattr(batch.events[0], field, None)
    else:
        setattr(batch.events[0], name, None)
    with pytest.raises(ValueError, match="primary"):
        write_deposits(str(path), batch)
    assert path.read_bytes() == original
    with h5py.File(path, "r+") as f:
        for field in FIELDS[:-1] if name == "primary_track_id" else (name,):
            del f[field]
    with pytest.raises(ValueError, match="primary"):
        read_deposits(str(path))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("primary_count", [1.0]),
        ("primary_count", [-1]),
        ("primary_count", [3]),
        ("primary_count", [[2]]),
        ("primary_count", np.int64(2)),
        ("primary_count", np.array([2], dtype="uint64")),
        ("primary_track_id", [1, 1]),
        ("primary_track_id", [-2, 1]),
        ("primary_track_id", [0, 2]),
        ("primary_track_id", [1.0, 2.0]),
        ("primary_track_id", [[1, 2]]),
        ("primary_track_id", [1]),
        ("primary_dx", [0, 0]),
        ("primary_dx", np.zeros(2, dtype="float32")),
        ("primary_dx", [[0.0, 0.0]]),
        ("primary_dy", [math.nan, 0.0]),
        ("primary_dz", [math.inf, 1.0]),
        ("primary_dz", [-math.inf, 1.0]),
        ("primary_dz", [0.0, 1.0]),
        ("primary_dz", [1.001, 1.0]),
        ("primary_dz", [1.0]),
    ],
)
def test_invalid_hdf5_schema_or_values(tmp_path, name, value):
    path = str(tmp_path / "deposit.h5")
    write_deposits(path, _batch(_event(Z, Z)))
    with h5py.File(path, "r+") as f:
        del f[name]
        f[name] = value
    with pytest.raises(ValueError, match="primary"):
        read_deposits(path)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("primary_count", True),
        ("primary_count", -1),
        ("primary_count", 2.0),
        ("primary_count", 1),
        ("primary_dx", [0.0]),
        ("primary_dy", [0.0, True]),
        ("primary_dz", [math.nan, 1.0]),
        ("primary_dz", [0.0, 1.0]),
        ("primary_track_id", [1, 1]),
        ("primary_track_id", [0, 2]),
        ("primary_track_id", [2**63, 1]),
        ("primary_track_id", [1, False]),
        ("primary_track_id", [1.0, 2.0]),
        ("primary_track_id", [1]),
    ],
)
def test_invalid_mutations_rejected_before_writing(tmp_path, name, value):
    path = tmp_path / "deposit.h5"
    batch = _batch(_event(Z, Z))
    setattr(batch.events[0], name, value)
    with pytest.raises(ValueError, match="primary"):
        write_deposits(str(path), batch)
    assert not path.exists()


def test_laser_omits_primary_columns(tmp_path):
    path = str(tmp_path / "deposit.h5")
    name = "LA01IR_top_Si"
    _, laser = load_component("laser", name)
    laser.update(pulse_energy=1e-12, groups=32)
    pulse = laser_deposits(Detector("HPK-Si-PiN"), laser, name)
    assert pulse.events and sum(pulse.events[0].e) > 0
    write_deposits(path, pulse)
    # A window with neither bound has no corresponding file attributes.
    assert pulse.windows == {"Device": (None, None)}
    assert read_deposits(path) == replace(pulse, windows={})
    with h5py.File(path) as file:
        assert not any(k.startswith("primary_") for k in file)


def test_gdml_placements_share_the_device_rotation():
    pin = Detector("HPK-Si-PiN")
    setup = {"geant4_model": "gdml_import"}
    single = layout_of({"Device": pin}, setup).slot("Device")
    assert project_primary(single, Z).local_direction == Z
    multi = layout_of(
        {"ref": pin, "dut": pin},
        dict(
            setup,
            along_beam=[
                "source",
                {"gap": 1000},
                {"slot": "ref"},
                {"gap": 1000},
                {"slot": "dut", "rotation_y": 15, "facing": "downstream"},
            ],
        ),
    )
    assert single_primary_slope(multi.slot("ref"), _event(Z)) == (0, 0, True, Z)
    sx, sy, forward, _ = single_primary_slope(multi.slot("dut"), _event(Z))
    assert not forward and sy == 0 and sx == pytest.approx(-math.tan(math.radians(15)))


def test_primary_totals_do_not_wrap_int64(tmp_path):
    path = str(tmp_path / "deposit.h5")
    batch = _batch(_event(number=1), _event(number=2), _event(number=3))
    write_deposits(path, batch)
    assert read_deposits(path) == batch
    with h5py.File(path, "r+") as f:
        f["primary_count"][:] = [2**63 - 1, 2**63 - 1, 2]
    with pytest.raises(ValueError, match="primary_dx"):
        read_deposits(path)


def test_primary_count_matches_recorded_events(tmp_path):
    path = str(tmp_path / "deposit.h5")
    write_deposits(path, _batch(_event(Z)))
    with h5py.File(path, "r+") as f:
        f.attrs["recorded_events"] = 2
    with pytest.raises(ValueError, match="primary_count"):
        read_deposits(path)


def test_schema_consistency_and_join():
    with pytest.raises(ValueError, match="primary"):
        _batch(_old(), _event(Z))
    with pytest.raises(ValueError, match="primary"):
        _batch(_event(Z), replace(_event(Z), primary_track_id=None))
    with pytest.raises(ValueError, match="primary"):
        joined([[_event(Z)], [_event(REST)]])
    (one,) = joined([[_event(Z, REST)], [_event(Z, REST)]])
    assert one.primary_count == 2 and len(one.e) == 2


def test_telescope_against_two_points_and_crossing():
    with project_root_context(PACKAGES_ROOT / "raser_bench" / "telescope"):
        setup = read_g4setup("telescope")
        pin = Detector("HPK-Si-PiN")
        devices = {f"ref{i}": pin for i in range(1, 7)}
        devices.update(dut1=Detector("ITk-Si-strip"), dut2=Detector("Su2020-Diamond"))
    setup["slots"] = {
        "dut1": dict(rotation_y=15, rotation_x=-5),
        "dut2": dict(facing="downstream", rotation_y=15, rotation_z=90),
        "ref4": dict(facing="downstream", rotation_z=180),
    }
    layout = layout_of(devices, setup)
    for name in ("ref1", "dut1", "dut2", "ref4"):
        placed = layout.slot(name)
        for direction in (Z, (0.12, -0.08, math.sqrt(1 - 0.12**2 - 0.08**2))):
            sx, sy, forward, u = single_primary_slope(placed, _event(direction))
            assert forward == (name in ("ref1", "dut1"))
            start = np.array(placed.front)
            front, back = placed.crossing(start, direction)
            assert front == pytest.approx(0, abs=1e-9)
            assert back - front == pytest.approx(placed.l_z / u[2], rel=1e-14)
            a = np.array(placed.to_device(*start))
            b = placed.to_device(*(start + 1000 * np.array(direction)))
            delta = b - a
            assert max(abs(delta[:2] / delta[2] - [sx, sy])) < 1e-13
        tangent = np.asarray(placed.matrix)[:, 0]
        assert project_primary(placed, tangent).status == "grazing"


@pytest.mark.parametrize("rotation", [90, 180, 270])
@pytest.mark.parametrize("world", [True, False])
def test_toy_stage_writes_world_direction_and_recovers_local(tmp_path, rotation, world):
    dev = Detector("HPK-Si-PiN")
    slot = dict(slot="Device", rotation_z=rotation, facing="downstream")
    setup = dict(DEVICE_ALONE, along_beam=["source", {"gap": 100}, slot])
    source = dict(kind="toy_mip", landau_sampling=False)
    if world:
        setup["source"] = dict(at=[-20, 10, 0], towards=[0, 0, 100])
    else:
        source.update(start=[200, 200, 0], end=[220, 190, 100])
    options = dict(
        det_name=dev.det_name,
        _files=dict(source=source, device=dev.device_dict, g4setup=setup),
        _node_paths={"deposit": str(tmp_path)},
        seed=7,
        fano=False,
        require="any",
        generated_per_job=1,
        generated_limit=1,
        plots=0,
    )
    deposits(options)
    path = str(tmp_path / "deposit.h5")
    placed = layout_of({"Device": dev}, setup).slot("Device")
    d = np.array([20, -10, 100]) / math.hypot(20, -10, 100)
    matrix = np.array(placed.matrix)
    expected = d if world else matrix @ d
    with h5py.File(path) as f:
        assert "primary_track_id" not in f and f["primary_count"][:].tolist() == [1]
        assert max(abs(np.array([f[k][0] for k in DIRECTIONS]) - expected)) < 1e-15
    (record,) = read_deposits(path).events
    sx, sy, forward, local = single_primary_slope(placed, record)
    assert max(abs(np.array(local) - (matrix.T @ d if world else d))) < 1e-15
    assert forward is (not world)
    if not world:
        assert (sx, sy) == pytest.approx((0.2, -0.1))
    with pytest.raises(Ended):
        deposits(dict(options, edep_min=100.0))
    empty = read_deposits(path)
    assert empty.events == [] and empty.primary_schema == "directions"
    with h5py.File(path) as f:
        assert all(f[k].shape == (0,) for k in FIELDS[:-1])
        assert "primary_track_id" not in f
