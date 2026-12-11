"""Breakdown integrals of fields of more dimensions: where they are taken,
what is cached, and how a column whose field changes sign is split."""

import itertools
import logging
import math
import pickle
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current.cal_current import CalCurrent
from raser.core.field import devsim_field
from raser.core.field.devsim_field import DevsimField
from raser.core.field.devsim_field import _breakdown_along
from raser.core.field.interpolation import interpolate_2d
from raser.core.field.interpolation import interpolate_3d
from raser.core.model.material import Material

COEFFICIENT = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient


def _device(**changes):
    device = dict(material="Si", avalanche_model="vanOverstraeten", temperature=300.0)
    device.update(changes)
    return SimpleNamespace(**device)


def _regular_field(fields_v_per_cm, depth_um=1.0):
    """A field of more dimensions stored on a regular mesh along x and z,
    with one field in each depth interval and no change along x."""
    depths = np.linspace(0.0, depth_um * 1e-4, len(fields_v_per_cm) + 1)
    potential = np.concatenate(
        [[0.0], -np.cumsum(np.asarray(fields_v_per_cm, dtype=float) * np.diff(depths))]
    )
    lateral = np.array([0.0, 50.0 * 1e-4])
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "z")
    field.potential_points = np.array([[x, z] for x in lateral for z in depths])
    field.potential_values = np.tile(potential, len(lateral))
    field.Potential = lambda x, z: float(np.interp(z, depths, potential))
    return field


class _BrokenField:
    """A field of more dimensions that breaks down before any carrier drifts."""

    axes = ("x", "z")

    def __init__(self):
        self.checks = 0

    def check_breakdown(self, my_d):
        self.checks += 1
        raise ValueError("device breaks down at 100.0 V")


def test_breakdown_is_checked_before_any_carrier_drifts(monkeypatch):
    drifts = []

    def drift_all(self, *args, **kwargs):
        drifts.append(1)
        return None

    monkeypatch.setattr(CalCurrent, "drift_all", drift_all)
    field = _BrokenField()

    with pytest.raises(ValueError, match="breaks down"):
        CalCurrent(
            _device(has_avalanche=True), field, [1.0], [[50.0, 50.0, 25.0, 0.0]],
            diffusion=False,
        )

    assert field.checks == 1
    assert drifts == []


def _count_breakdown_along(monkeypatch):
    calls = []
    integrate = devsim_field._breakdown_along

    def counted(*args):
        calls.append(args)
        return integrate(*args)

    monkeypatch.setattr(devsim_field, "_breakdown_along", counted)
    return calls


def test_the_breakdown_integral_is_cached_for_the_same_device_model(monkeypatch):
    field = _regular_field([2.2e5])
    calls = _count_breakdown_along(monkeypatch)

    first = field.check_breakdown(_device())
    per_column = len(calls)
    assert first < 1
    assert per_column == 2  # one line per lateral coordinate of the mesh

    assert field.check_breakdown(_device()) == first
    assert len(calls) == per_column

    # a change of temperature is another key: the coefficients change, so
    # the integral is taken again rather than the cached one returned
    warmer = field.check_breakdown(_device(temperature=400.0))
    assert len(calls) > per_column
    assert warmer != first


def test_a_breakdown_failure_is_cached_for_the_same_device_model(monkeypatch):
    field = _regular_field([5.0e5], depth_um=3.0)
    calls = _count_breakdown_along(monkeypatch)

    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        field.check_breakdown(_device())
    failed = len(calls)
    assert failed == 2

    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        field.check_breakdown(_device())
    assert len(calls) == failed

    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        field.check_breakdown(_device(avalanche_model="Okuto"))
    assert len(calls) > failed


def test_a_column_whose_field_changes_sign_is_integrated_run_by_run():
    # 1.9 um at 3e5 V/cm forwards, then 1.9 um at 3e5 V/cm backwards: each
    # run alone is below breakdown, while chaining both through one
    # direction would multiply the second run's holes by the first's growth
    depths = np.array([0.0, 1.9, 3.8]) * 1e-4
    potential = np.array([0.0, -3.0e5 * 1.9e-4, 0.0])
    field, log_gain, det = _breakdown_along(depths, potential, COEFFICIENT, 300.0)

    forward = _breakdown_along(depths[:2], potential[:2], COEFFICIENT, 300.0)[2]
    backward = _breakdown_along(depths[1:], potential[1:], COEFFICIENT, 300.0)[2]

    assert field.tolist() == pytest.approx([3.0e5, -3.0e5])
    assert log_gain.shape == (len(depths) - 1, 2)
    assert 0.0 < forward < 1.0 and 0.0 < backward < 1.0
    assert det == pytest.approx(max(forward, backward), rel=1e-12)

    stored = _regular_field([3.0e5, -3.0e5], depth_um=3.8)
    assert stored.check_breakdown(_device()) == pytest.approx(det, rel=1e-12)


def test_a_zero_field_interval_separates_the_runs_it_lies_between():
    depths = np.array([0.0, 1.9, 3.8, 5.7]) * 1e-4
    potential = np.array([0.0, -3.0e5 * 1.9e-4, -3.0e5 * 1.9e-4, -6.0e5 * 1.9e-4])
    field, log_gain, det = _breakdown_along(depths, potential, COEFFICIENT, 300.0)

    first = _breakdown_along(depths[:2], potential[:2], COEFFICIENT, 300.0)[2]
    second = _breakdown_along(depths[2:], potential[2:], COEFFICIENT, 300.0)[2]

    assert field.tolist() == pytest.approx([3.0e5, 0.0, 3.0e5])
    # a pair made where the field is zero does not drift and has no gain
    assert log_gain[1].tolist() == [0.0, 0.0]
    assert det == pytest.approx(max(first, second), rel=1e-12)

    stored = _regular_field([3.0e5, 0.0, 3.0e5], depth_um=5.7)
    assert stored.check_breakdown(_device()) == pytest.approx(det, rel=1e-12)


def test_zero_hole_ionization_behind_a_large_growth_still_breaks_down():
    # 6e5 V/cm over 200 um, then 1e5 V/cm over 200 um, where the hole
    # ionization coefficient is zero: 0 * inf must not hide the breakdown
    depths = np.array([0.0, 200.0, 400.0]) * 1e-4
    potential = np.array(
        [0.0, -6.0e5 * 200.0e-4, -6.0e5 * 200.0e-4 - 1.0e5 * 200.0e-4]
    )
    _, _, det = _breakdown_along(depths, potential, COEFFICIENT, 300.0)

    assert det == math.inf
    stored = _regular_field([6.0e5, 1.0e5], depth_um=400.0)
    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        stored.check_breakdown(_device())


def _irregular_3d_field(thin_layer):
    """A potential cloud whose lateral nodes are shifted from one depth layer
    to the next, so it is not a regular tensor grid; `thin_layer` adds a
    100 V drop across the 0.5 um between 200 and 200.5 um."""
    depth_um = np.array([0.0, 100.0, 200.0, 200.5, 250.0, 300.0])
    lateral = np.linspace(0.0, 300.0, 4)
    cloud = []
    for layer, depth in enumerate(depth_um):
        for x in lateral:
            for y in lateral:
                cloud.append([x + 0.1 * layer, y + 0.2 * layer, depth])
    points = np.array(cloud, dtype=float) * 1e-4
    values = -1.0e4 * points[:, 2]
    if thin_layer:
        values[points[:, 2] >= 200.5e-4] -= 100.0

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.interpolation_bins = None
    field.potential_points = points
    field.potential_values = values
    field.Potential = interpolate_3d({"points": points, "values": values})
    return field


def test_a_thin_gain_layer_is_reported_when_3d_interpolation_flattens_it(caplog):
    field = _irregular_3d_field(thin_layer=True)

    with caplog.at_level(logging.WARNING, logger="raser.core.field.devsim_field"):
        field.check_breakdown(_device())

    flattened = [
        record for record in caplog.records
        if record.levelno == logging.WARNING and "underestimated" in record.getMessage()
    ]
    assert len(flattened) == 1
    message = flattened[0].getMessage()
    assert "device" in message and "100.0 V" in message
    assert "V/cm" in message


def test_a_uniform_field_on_an_irregular_3d_mesh_is_not_reported(caplog):
    field = _irregular_3d_field(thin_layer=False)

    with caplog.at_level(logging.WARNING, logger="raser.core.field.devsim_field"):
        field.check_breakdown(_device())

    assert not [
        record for record in caplog.records
        if record.levelno == logging.WARNING and "underestimated" in record.getMessage()
    ]


def test_a_tilted_uniform_field_on_an_irregular_3d_mesh_is_not_reported(caplog):
    field = _irregular_3d_field(thin_layer=False)
    values = -1.0e4 * np.sum(field.potential_points, axis=1)
    field.potential_values = values
    field.Potential = interpolate_3d({"points": field.potential_points, "values": values})

    assert field._raw_peak_field() == pytest.approx(1.0e4, rel=1e-10)
    with caplog.at_level(logging.WARNING, logger="raser.core.field.devsim_field"):
        field.check_breakdown(_device())

    assert not [
        record for record in caplog.records
        if record.levelno == logging.WARNING and "underestimated" in record.getMessage()
    ]


def test_a_thin_gain_layer_with_finer_lateral_mesh_is_still_reported(caplog):
    # Lateral spacing (0.2 um) is finer than the 0.5 um gain layer, so the
    # 8 nearest Euclidean neighbours of every node lie in the same z plane.
    depth_um = np.array([0.0, 100.0, 200.0, 200.5, 250.0, 300.0])
    lateral = np.linspace(0.0, 2.0, 11)
    cloud = []
    for layer, depth in enumerate(depth_um):
        for x in lateral:
            for y in lateral:
                cloud.append([x + 0.02 * layer, y + 0.03 * layer, depth])
    points = np.array(cloud, dtype=float) * 1e-4
    values = -1.0e4 * points[:, 2]
    values[points[:, 2] >= 200.5e-4] -= 100.0

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.interpolation_bins = None
    field.potential_points = points
    field.potential_values = values
    field.Potential = interpolate_3d({"points": points, "values": values})

    assert field._raw_peak_field() > 1.5e6
    with caplog.at_level(logging.WARNING, logger="raser.core.field.devsim_field"):
        field.check_breakdown(_device())

    flattened = [
        record for record in caplog.records
        if record.levelno == logging.WARNING and "underestimated" in record.getMessage()
    ]
    assert len(flattened) == 1


def test_a_thin_gain_layer_with_over_256_layers_reports_warning(caplog):
    # 270 z-layers x 20 points/layer = 5400 points, exceeding 256 unique z
    # values, with 0.05 um lateral spacing (< 0.5 um minimum z step) so all
    # 16 nearest Euclidean neighbours of every node lie in the same z plane.
    depth_um = np.concatenate(
        [np.linspace(0.0, 200.0, 201), [200.5], np.linspace(201.5, 268.5, 68)]
    )
    xs = np.linspace(0.0, 0.15, 4)
    ys = np.linspace(0.0, 0.20, 5)
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    base_x = gx.ravel()
    base_y = gy.ravel()
    parity = (np.arange(len(depth_um)) % 2)[:, None]
    px = (base_x[None, :] + 0.002 * parity).ravel()
    py = (base_y[None, :] + 0.003 * parity).ravel()
    pz = np.repeat(depth_um, len(base_x))
    points = np.column_stack([px, py, pz]) * 1e-4
    values = -1.0e4 * points[:, 2]
    values[points[:, 2] >= 200.5e-4] -= 100.0

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.interpolation_bins = None
    field.potential_points = points
    field.potential_values = values
    field.Potential = interpolate_3d({"points": points, "values": values})

    assert field._raw_peak_field() > 1.5e6
    with caplog.at_level(logging.WARNING, logger="raser.core.field.devsim_field"):
        field.check_breakdown(_device())

    flattened = [
        record for record in caplog.records
        if record.levelno == logging.WARNING and "underestimated" in record.getMessage()
    ]
    assert len(flattened) == 1


def test_raw_peak_field_selects_closer_distant_z_layer_over_far_adjacent_layer():
    # Four layers of 20 nodes each: z=1 is shifted by +5 laterally (distance
    # ~5.10 from z=0), whereas z=2 sits directly below z=0 at distance 2.0.
    xs = np.linspace(0.0, 0.3, 4)
    ys = np.linspace(0.0, 0.4, 5)
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    base_x = gx.ravel()
    base_y = gy.ravel()

    layer_specs = [
        (0.0, 0.0, 0.0),
        (5.0, 1.0, -100.0),
        (0.0, 2.0, -100.0),
        (5.0, 3.0, -100.0),
    ]
    pts_parts, val_parts = [], []
    for x_shift, z_val, pot in layer_specs:
        pts_parts.append(
            np.column_stack([base_x + x_shift, base_y, np.full_like(base_x, z_val)])
        )
        val_parts.append(np.full_like(base_x, pot))

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.potential_points = np.vstack(pts_parts)
    field.potential_values = np.concatenate(val_parts)

    assert field._raw_peak_field() == pytest.approx(50.0, rel=1e-10)


def test_raw_peak_field_filters_critical_tolerance_band_per_node():
    # span = 1.0 (plane_tol = 1e-9). Query layer mixes z=0 and z=0.8e-12;
    # critical layer at z=1.0004e-9 and z=1.0011e-9 has min_gap <= 1e-9 < max_gap.
    xs = np.linspace(0.0, 1.0e-10, 2)
    ys = np.linspace(0.0, 4.0e-10, 5)
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    bx10, by10 = gx.ravel(), gy.ravel()

    # Case A: z=0 must not skip the critical layer and fall back to z=1.0.
    pts_a = np.vstack(
        [
            np.column_stack([bx10, by10, np.full(10, 0.0)]),
            np.column_stack([bx10, by10, np.full(10, 0.8e-12)]),
            np.column_stack([bx10, by10, np.full(10, 1.0004e-9)]),
            np.column_stack([bx10, by10, np.full(10, 1.0011e-9)]),
            np.column_stack([bx10, by10, np.full(10, 1.0)]),
        ]
    )
    vals_a = np.concatenate(
        [
            np.zeros(20),
            np.full(20, -1.0e-6),
            np.zeros(10),
        ]
    )
    field_a = object.__new__(DevsimField)
    field_a.name, field_a.voltage, field_a.axes = "device", 100.0, ("x", "y", "z")
    field_a.potential_points = pts_a
    field_a.potential_values = vals_a
    assert field_a._raw_peak_field() > 500.0

    # Case B: z=0.8e-12 must still exclude z=1.0004e-9 (|dz| = 0.9996e-9 <= 1e-9).
    xs4 = np.linspace(0.0, 3.0e-10, 4)
    gx4, gy4 = np.meshgrid(xs4, ys, indexing="ij")
    bx20, by20 = gx4.ravel(), gy4.ravel()
    pts_b = np.vstack(
        [
            np.column_stack([bx20, by20, np.full(20, 0.8e-12)]),
            np.column_stack([bx20, by20, np.full(20, 1.0004e-9)]),
            np.column_stack([bx20 + 10.0, by20, np.full(20, 1.0011e-9)]),
            np.column_stack([bx20, by20, np.full(20, 1.0)]),
        ]
    )
    vals_b = np.concatenate([np.full(20, -1.0), np.zeros(60)])
    field_b = object.__new__(DevsimField)
    field_b.name, field_b.voltage, field_b.axes = "device", 100.0, ("x", "y", "z")
    field_b.potential_points = pts_b
    field_b.potential_values = vals_b
    assert field_b._raw_peak_field() == pytest.approx(1.0, rel=1e-6)


def test_breakdown_cache_is_isolated_between_field_instances(monkeypatch):
    first = _regular_field([2.2e5])
    second = _regular_field([2.2e5])
    calls = _count_breakdown_along(monkeypatch)

    value_first = first.check_breakdown(_device())
    assert len(calls) == 2

    value_second = second.check_breakdown(_device())
    assert value_second == value_first
    assert len(calls) == 4


def test_a_non_finite_column_potential_failure_is_cached(monkeypatch):
    depths = np.array([0.0, 0.5, 1.0]) * 1e-4
    lateral = np.array([0.0, 50.0 * 1e-4])
    # Irregular 2D cloud (missing one node so columns look up via Potential)
    points = np.array([[x, z] for x in lateral for z in depths][:-1])
    values = -1.0e4 * points[:, 1]
    lookups = []

    def bad_potential(x, z):
        lookups.append((x, z))
        if x > 0.0 and z > 0.6e-4:
            return math.nan
        return -1.0e4 * z

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "z")
    field.potential_points = points
    field.potential_values = values
    field.Potential = bad_potential

    with pytest.raises(ValueError, match="not defined along the column"):
        field.check_breakdown(_device())
    first_lookups = len(lookups)
    assert first_lookups > 0

    with pytest.raises(ValueError, match="not defined along the column"):
        field.check_breakdown(_device())
    assert len(lookups) == first_lookups

    with pytest.raises(ValueError, match="not defined along the column"):
        field.check_breakdown(_device(temperature=400.0))
    assert len(lookups) > first_lookups


def _planar(nodes_um, fields_v_per_cm):
    """A one-dimensional field with one field in each interval between the nodes."""
    nodes = np.array(nodes_um) * 1e-4
    potential = np.concatenate([[0.0], -np.cumsum(np.array(fields_v_per_cm) * np.diff(nodes))])
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("z",)
    field.potential_points = nodes.reshape(-1, 1)
    field.get_potential = lambda x, y, z: float(np.interp(z * 1e-4, nodes, potential))
    return field


def test_both_faces_of_a_mirrored_column_have_the_gain_of_one_run():
    # 1.9 um at 3e5 V/cm, then its mirror: the electrons of each run leave by
    # the outer face, so a hole made at either outer face crosses one run only
    field = _planar([0.0, 1.9, 3.8], [3.0e5, -3.0e5])
    device = SimpleNamespace(**vars(_device()), l_x=100.0, l_y=100.0)
    electrons, holes = COEFFICIENT(3.0e5, -1, 300.0), COEFFICIENT(3.0e5, +1, 300.0)
    run = holes * math.expm1((electrons - holes) * 1.9e-4) / (electrons - holes)
    one_run = run / (1 - run)

    # a pair made at the middle sends its electron across a whole run
    middle = math.exp((electrons - holes) * 1.9e-4) / (1 - run) - 1
    assert one_run == pytest.approx(9.978, rel=1e-3)
    assert field.planar_gain_at(device, 0.0) == pytest.approx(one_run, rel=1e-9)
    assert field.planar_gain_at(device, 3.8) == pytest.approx(one_run, rel=1e-9)
    # the bulk of the run that holds the peak field ends at the sign change,
    # where a pair sends its electron across the whole run
    assert field.planar_gain(device) == pytest.approx(middle, rel=1e-9)
    assert field.planar_gain_at(device, 1.9) == pytest.approx(middle, rel=1e-9)


def test_an_irregular_3d_field_breaks_down_in_the_grid_the_current_reads():
    # a uniform 1e5 V/cm over 10 um, below breakdown, on a 4 x 4 cloud with
    # one corner missing: the resampled grid between its two depths is not
    # uniform, and it is that grid the carriers drift in
    lateral, depth = np.arange(4) * 5.0e-6, 1.0e-3
    points = np.array(list(itertools.product(lateral, lateral, [0.0, depth])))[:-1]
    values = -1.0e5 * points[:, 2]
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.interpolation_bins = None
    field.potential_points, field.potential_values = points, values
    field.Potential = interpolate_3d({"points": points, "values": values})
    grid = np.linspace(0.0, depth, 30)
    column = [field.Potential(lateral[1], lateral[1], z) for z in grid]

    # Smooth van Overstraeten below 1.75e5 V/cm gives a tiny non-zero integral
    # (~1.9e-6 << 1) at 1e5 V/cm over 10 um (was exact 0.0 with the 1.75e5 cut).
    raw_integral = _breakdown_along(points[:2, 2], values[:2], COEFFICIENT, 300.0)[2]
    assert 0.0 < raw_integral < 1e-5
    assert _breakdown_along(grid, np.array(column), COEFFICIENT, 300.0)[2] > 1
    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        field.check_breakdown(_device())


def _thirty_depths():
    # the 4 x 4 cloud with one corner missing above: its stored nodes give
    # I = 0, the 30 depths of the resampled grid at x = y = 0 give I = 81.75
    lateral = np.arange(4) * 5.0e-6
    points = np.array(list(itertools.product(lateral, lateral, [0.0, 1.0e-3])))[:-1]
    return points, -1.0e5 * points[:, 2], None


def _stored_column_between_grid_columns():
    # 2 x 2 grid columns at x = 0, 100 um; the stored column at x = 10 um,
    # y = 0 mixes 0.9 of x = 0 (+3e5, -1e4, +3e5 V/cm, I = 0.909 per run)
    # with 0.1 of x = 100 um (1e5 V/cm): +2.8e5, +1e3, +2.8e5, one run, I = 2.148
    depths, xs, ys = (
        np.linspace(0.0, 5.7e-4, 4),
        np.array([0.0, 1.0e-3, 1.0e-2]),
        [0.0, 2.0e-3],
    )
    left = -np.concatenate([[0.0], np.cumsum(np.diff(depths) * [3.0e5, -1.0e4, 3.0e5])])
    nodes = np.array(
        [
            (x, y, z, (1 - x / xs[-1]) * left[k] - x / xs[-1] * 1.0e5 * z)
            for x in xs
            for y in ys
            for k, z in enumerate(depths)
            if (x, y) != (xs[1], ys[1])
        ]
    )
    return nodes[:, :3], nodes[:, 3], {"x": 2, "y": 2, "z": 4}


@pytest.mark.parametrize(
    "cloud, message",
    [
        (_thirty_depths, "integral is 81.75 at x = 0 um, y = 0 um"),
        (
            _stored_column_between_grid_columns,
            "integral is 2.148 at x = 10 um, y = 0 um",
        ),
    ],
)
def test_an_irregular_3d_field_is_integrated_on_the_grid_and_the_stored_columns(
    cloud, message
):
    points, values, bins = cloud()
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.interpolation_bins = bins
    field.potential_points, field.potential_values = points, values
    field.Potential = interpolate_3d({"points": points, "values": values}, bins=bins)

    with pytest.raises(ValueError, match=message):
        field.check_breakdown(_device())


def test_every_column_of_an_irregular_2d_field_is_integrated():
    # 201 columns at 1e5 V/cm over 10 um, one node missing from column 10;
    # only column 100 has a 150 V drop across its first 3 um
    lateral, depths = np.arange(201) * 1.0e-4, np.array([0.0, 3.0, 10.0]) * 1.0e-4
    points = np.array([
        (x, z) for i, x in enumerate(lateral) for k, z in enumerate(depths) if (i, k) != (10, 1)
    ])
    values = -1.0e5 * points[:, 1]
    values[(points[:, 0] == lateral[100]) & (points[:, 1] == depths[1])] = -150.0
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "z")
    field.potential_points, field.potential_values = points, values
    field.Potential = interpolate_2d({"points": points, "values": values})

    with pytest.raises(ValueError, match="breaks down at 100.0 V.* at x = 100 um"):
        field.check_breakdown(_device())


@pytest.mark.parametrize("first, second", [(1.0e5, 5.0e5), (5.0e5, 1.0e5)])
def test_a_reloaded_potential_is_checked_again(tmp_path, first, second):
    # 3 um at a field below breakdown and at one beyond it
    points = np.array(list(itertools.product([0.0, 1.0e-3], [0.0, 3.0e-4])))
    files = {}
    for strength in (first, second):
        files[strength] = tmp_path / "{:g}.pkl".format(strength)
        files[strength].write_bytes(pickle.dumps(
            {"points": points, "values": -strength * points[:, 1], "metadata": {"dimension": 2}}
        ))
    field = _regular_field([0.0])

    for strength in (first, second):
        field.set_potential(files[strength])
        if strength > 2.0e5:
            with pytest.raises(ValueError, match="breaks down at 100.0 V"):
                field.check_breakdown(_device())
        else:
            # Smooth van Overstraeten at 1e5 V/cm over 3 um gives ~5.6e-7 << 1
            # (was exact 0.0 before removing the 1.75e5 V/cm cut).
            expected_low = _breakdown_along(
                np.array([0.0, 3.0e-4]), np.array([0.0, -strength * 3.0e-4]), COEFFICIENT, 300.0
            )[2]
            assert field.check_breakdown(_device()) == pytest.approx(expected_low, rel=1e-9, abs=0.0)
            assert expected_low < 1e-5


def test_a_breakdown_integral_that_is_not_a_number_is_a_failure():
    field = _regular_field([3.0e5], depth_um=3.0)
    device = _device(temperature=math.nan)

    _, _, det = _breakdown_along(np.array([0.0, 3.0e-4]), np.array([0.0, -90.0]), COEFFICIENT, math.nan)
    assert math.isnan(det)
    with pytest.raises(ValueError, match="not a number at x = 0 um"):
        field.check_breakdown(device)
    assert list(field._breakdown_cache.values())[0][1] is None
