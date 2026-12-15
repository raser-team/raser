"""Gain along the drift paths, in fields of more than one dimension."""

import json
import math
import pickle
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser.supports import seeding
from raser.core.current import cal_current
from raser.core.current.cal_current import CalCurrent
from raser.core.current.drift import max_drift_time_of
from raser.core.device.geometry import Placement
from raser.core.field.devsim_field import DevsimField
from raser.core.model.material import Material

FIELD = (
    2.2e5  # V/cm along z, within the measured range of the van Overstraeten - de Man model
)


class _Field:
    """A uniform field stored in x and z, so that the gain is taken along the paths."""

    axes: tuple[str, ...] = ("x", "z")
    cells_either_side = 0
    placement = Placement(("z",))
    interfaces: tuple[float, ...] = ()

    def field_segments(self, start, end):
        dz = end[2] - start[2]
        crossings = ((z - start[2]) / dz for z in self.interfaces) if dz else ()
        cuts = [0.0, *sorted(t for t in crossings if 0 < t < 1), 1.0]
        for first, last in zip(cuts, cuts[1:]):
            field = self.get_e_field(0.0, 0.0, start[2] + (first + last) / 2 * dz)
            yield first, last, field, field

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, FIELD)

    def get_doping(self, x, y, z):
        return 0.0

    def get_conductive(self, x, y, z):
        return False

    def get_w_p(self, x, y, z, electrode):
        return 1.0 - z / 50.0

    def check_breakdown(self, my_d):
        return 0.0


def _device(**changes):
    device = dict(
        dimension=2, is_plugin=lambda: False, material="Si", mobility_model=None, temperature=300.0,
        l_x=100.0, l_y=100.0, l_z=50.0, p_x=100.0, p_y=100.0, x_ele_num=1, y_ele_num=1,
        read_ele_num=1, read_out_contact=[{"x_span": 0, "y_span": 0, "name": "top"}],
        irradiation_model=None, det_model="planar", voltage=200.0, has_avalanche=True,
        avalanche_model="vanOverstraeten", det_name="uniform",
    )
    device.update(changes)
    return SimpleNamespace(**device)


STARTS = [[50.0, 50.0, z, 0.0] for z in (10.0, 25.0, 40.0)]
PAIRS = [100.0, 100.0, 100.0]


def test_a_gain_that_needs_more_clusters_than_allowed_stops_with_an_error() -> None:
    with pytest.raises(ValueError, match="gain_max_carriers = 1"):
        CalCurrent(_device(gain_max_carriers=1), _Field(), PAIRS, STARTS, diffusion=False)


def test_pairs_too_few_to_emit_on_the_way_are_emitted_at_the_end_of_the_path(caplog) -> None:
    caplog.set_level("INFO", logger=cal_current.__name__)
    # with a threshold no segment reaches, every gain pair is still made: each
    # electron multiplies over the depth z it drifts, each hole over 50 um - z
    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient
    expected = sum(
        pairs * math.expm1(alpha(FIELD, -1, 300.0) * z * 1e-4)
        + pairs * math.expm1(alpha(FIELD, 1, 300.0) * (50.0 - z) * 1e-4)
        for pairs, (_, _, z, _) in zip(PAIRS, STARTS)
    )

    current = CalCurrent(_device(gain_pair_threshold=1e30), _Field(), PAIRS, STARTS, diffusion=False)

    assert sum(current.gain_current.hole_system.carriers) == pytest.approx(expected, rel=1e-6)
    assert len(current.gain_current.hole_system.carriers) == 6
    gain_message, = [m for m in caplog.messages if m.startswith("Avalanche generated ")]
    pairs, clusters = gain_message.removeprefix("Avalanche generated ").split(" electron-hole pairs in ")
    assert float(pairs) == pytest.approx(expected, rel=1e-5)
    assert clusters == "6 clusters"
    # each path's pairs start at their pair-weighted middle: growing as
    # exp(alpha s) over the length L a cluster drifts, s from its start,
    # they start L exp(alpha L) / (exp(alpha L) - 1) - 1 / alpha from it
    def middle(alpha, length):
        return length * math.exp(alpha * length) / math.expm1(alpha * length) - 1.0 / alpha

    electron = alpha(FIELD, -1, 300.0) * 1e-4  # /um
    hole = alpha(FIELD, 1, 300.0) * 1e-4
    places = sorted(
        [z - middle(electron, z) for _, _, z, _ in STARTS] + [z + middle(hole, 50.0 - z) for _, _, z, _ in STARTS]
    )
    births = sorted(float(path[0][2]) for path in current.gain_current.hole_system.paths)
    assert births == pytest.approx(places, abs=0.3)


class _ThinLayer(_Field):
    """Gain only between z = 10 and 11 um: an electron from the top face multiplies once."""

    interfaces = (10.0, 11.0)

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, 3e5 if 10.0 < z < 11.0 else 5e4)


def test_a_gain_that_needs_more_slices_than_places_left_stops_with_an_error() -> None:
    # one emission of four slices, with one place left: not one cluster in their stead
    with pytest.raises(ValueError, match="gain_max_carriers = 1"):
        CalCurrent(
            _device(gain_max_carriers=1, local_gain_emit_slices=4), _ThinLayer(),
            [100.0], [[50.0, 50.0, 50.0, 0.0]], diffusion=False,
        )


def test_a_gain_that_needs_exactly_the_allowed_clusters_is_made_whole(
    monkeypatch,
) -> None:
    # The electron starts just outside the layer and crosses it in one step.
    monkeypatch.setitem(cal_current.delta_t, 2, 20e-12)
    current = CalCurrent(
        _device(gain_max_carriers=4, local_gain_emit_slices=4),
        _ThinLayer(),
        [100.0],
        [[50.0, 50.0, 11.1, 0.0]],
        diffusion=False,
    )

    births = sorted(
        float(path[0][2]) for path in current.gain_current.hole_system.paths
    )
    assert len(births) == 4
    assert births[-1] - births[0] > 0.5


class _TwoLayers(_Field):
    """Gain between z = 30 and 32 um and between 10 and 12 um, little elsewhere."""

    interfaces = (10.0, 12.0, 30.0, 32.0)

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, FIELD if 10.0 < z < 12.0 or 30.0 < z < 32.0 else 5e4)


@pytest.mark.parametrize(
    ("initial_pairs", "threshold"),
    [
        (1.0, 1e30),
        (0.01, 0.05),
    ],
)
def test_gain_pairs_too_few_to_emit_start_in_the_layer_they_grew_in(
    initial_pairs: float, threshold: float
) -> None:
    # An electron from the top face multiplies in two separated layers with a
    # 5e4 V/cm low-field drift gap between them: smooth van Overstraeten has tiny
    # positive alpha in the gap, yet each layer's pairs must start in their own
    # layer and conserve total charge.
    current = CalCurrent(
        _device(gain_pair_threshold=threshold),
        _TwoLayers(),
        [initial_pairs],
        [[50.0, 50.0, 50.0, 0.0]],
        diffusion=False,
    )

    gain = current.gain_current.hole_system
    births = sorted((float(path[0][2]), float(charge)) for charge, path in zip(gain.carriers, gain.paths))
    assert len(births) == 2
    assert 9.0 < births[0][0] < 12.5 and 29.0 < births[1][0] < 32.5
    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient
    expected_total = initial_pairs * math.expm1(
        alpha(FIELD, -1, 300.0) * 4.0e-4 + alpha(5e4, -1, 300.0) * 46.0e-4
    )
    assert sum(charge for _, charge in births) == pytest.approx(expected_total, rel=1e-6)
    expected_first = initial_pairs * math.expm1(alpha(FIELD, -1, 300.0) * 2.0e-4)
    assert births[1][1] == pytest.approx(expected_first, rel=1e-5)


class _UniformField(_Field):
    """Uniform electric field throughout the 50 um silicon slab."""

    def __init__(self, field_v_cm: float) -> None:
        self._field = field_v_cm

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, self._field)


# Deliberate change: discarding sub-ppm pending_pairs mid-path instead of keeping
# them pending until the path finishes or reaches 1e-6 * initial_pairs.
@pytest.mark.parametrize(
    ("initial_pairs", "threshold", "dt"),
    [
        (1e6, 0.05, 5e-12),
        (1e6, 10.0, 5e-12),
        (1e6, 0.05, 20e-12),
        (1.0, 0.0, 5e-12),
    ],
)
def test_local_gain_preserves_sub_ppm_step_accumulation_on_moderate_uniform_field(
    monkeypatch, initial_pairs: float, threshold: float, dt: float
) -> None:
    field_v_cm = 67000.0
    monkeypatch.setitem(cal_current.delta_t, 2, dt)
    current = CalCurrent(
        _device(gain_pair_threshold=threshold),
        _UniformField(field_v_cm),
        [initial_pairs],
        [[50.0, 50.0, 50.0, 0.0]],
        diffusion=False,
    )
    gain = current.gain_current.hole_system
    assert gain is not None and len(gain.carriers) > 0
    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient
    expected = initial_pairs * math.expm1(alpha(field_v_cm, -1, 300.0) * 50.0e-4)
    assert sum(gain.carriers) == pytest.approx(expected, rel=1e-6)


def test_local_gain_suppresses_pure_weak_field_sub_ppm_path() -> None:
    current = CalCurrent(
        _device(gain_pair_threshold=0.05),
        _UniformField(50000.0),
        [1.0],
        [[50.0, 50.0, 50.0, 0.0]],
        diffusion=False,
    )
    assert current.gain_current.hole_system is None


class _ModerateTwoLayers(_Field):
    """Two moderate 67 kV/cm layers (30-31 and 10-12 um) separated by 40 kV/cm."""

    interfaces = (10.0, 12.0, 30.0, 31.0)

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, 67000.0 if 10.0 < z < 12.0 or 30.0 < z < 31.0 else 40000.0)


# Deliberate change: keeping sub-ppm Layer 1 segments inside the same pending list
# across the low-field gap so Layer 1 and Layer 2 collapse into a gap centroid.
@pytest.mark.parametrize(
    ("initial_pairs", "threshold", "dt"),
    [
        (1.0, 0.05, 5e-12),
        (1.0, 0.05, 20e-12),
        (1e6, 0.05, 5e-12),
        (1e6, 0.05, 20e-12),
        (1.0, 0.0, 5e-12),
    ],
)
def test_local_gain_does_not_merge_sub_ppm_first_layer_into_gap(
    monkeypatch, initial_pairs: float, threshold: float, dt: float
) -> None:
    monkeypatch.setitem(cal_current.delta_t, 2, dt)
    current = CalCurrent(
        _device(gain_pair_threshold=threshold),
        _ModerateTwoLayers(),
        [initial_pairs],
        [[50.0, 50.0, 50.0, 0.0]],
        diffusion=False,
    )
    gain = current.gain_current.hole_system
    assert gain is not None
    births = [(float(path[0][2]), float(q)) for path, q in zip(gain.paths, gain.carriers)]
    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient
    a_hi = alpha(67000.0, -1, 300.0)
    a_lo = alpha(40000.0, -1, 300.0)
    expected_total = initial_pairs * math.expm1((3.0 * a_hi + 47.0 * a_lo) * 1e-4)
    expected_layer1 = initial_pairs * math.expm1(a_hi * 1.0e-4)
    expected_layer2 = initial_pairs * math.expm1(a_hi * 2.0e-4)
    layer1_q = sum(q for z, q in births if 30.0 <= z <= 31.0)
    gap_q = sum(q for z, q in births if 12.0 < z < 30.0)
    layer2_q = sum(q for z, q in births if 10.0 <= z <= 12.0)
    assert sum(q for _, q in births) == pytest.approx(expected_total, rel=1e-6)
    assert layer1_q == pytest.approx(expected_layer1, rel=1e-4)
    assert layer2_q == pytest.approx(expected_layer2, rel=1e-4)
    assert gap_q / expected_total < 1e-4


class _Trapping(_Field):
    """Electrons and holes trapped at 2e9 /s everywhere."""

    def get_trap_e(self, x, y, z):
        return 2.0e9

    def get_trap_h(self, x, y, z):
        return 2.0e9


def test_the_gain_along_a_path_multiplies_only_the_carriers_not_yet_trapped():
    # an electron cluster from z = 40 um to the face at 0, at the speed v of
    # its path: dN = N (alpha dz - r dt), so it makes N0 alpha / k (exp(k z) - 1)
    # gain pairs, k = alpha - r / v; holes from the top face make none
    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient(FIELD, -1, 300.0) * 1e-4  # /um
    current = CalCurrent(
        _device(irradiation_model="constant", gain_pair_threshold=1e30), _Trapping(),
        [100.0], [[50.0, 50.0, 40.0, 0.0]], diffusion=False,
    )

    electron = current.electron_system.paths[0]
    speed = 40.0 / electron[-1][3]  # um/s
    k = alpha - 2.0e9 / speed
    made = sum(
        carriers for carriers, path in zip(current.gain_current.hole_system.carriers, current.gain_current.hole_system.paths)
        if path[0][2] < 39.0
    )
    assert made == pytest.approx(100.0 * alpha / k * math.expm1(k * 40.0), rel=0.02)
    assert made < 0.9 * 100.0 * math.expm1(alpha * 40.0)


def test_the_gain_pairs_are_trapped_as_they_drift_from_where_they_start():
    current = CalCurrent(
        _device(irradiation_model="constant"), _Trapping(), [100.0], [[50.0, 50.0, 40.0, 0.0]], diffusion=False,
    )

    gain = current.gain_current.hole_system
    longest = max(range(len(gain.paths)), key=lambda k: gain.paths[k][-1][3] - gain.paths[k][0][3])
    duration = gain.paths[longest][-1][3] - gain.paths[longest][0][3]
    assert gain.remaining[longest][-1] / gain.carriers[longest] == pytest.approx(math.exp(-2.0e9 * duration), rel=0.02)


@pytest.mark.parametrize("dimension", [2, 3])
def test_gain_crosses_a_thin_cell_layer_with_any_step_size_and_diffusion(
    tmp_path, monkeypatch, dimension
) -> None:
    # The hole crosses a 0.05 um layer, much thinner than its coarsest drift step.
    depths = np.array([0.0, 29.9, 29.95, 50.0])
    potential = np.r_[0.0, -np.cumsum(np.diff(depths) * [5e4, FIELD, 5e4] * 1e-4)]
    axes = ("z", "x") if dimension == 2 else ("z", "y", "x")
    lateral = (
        np.array([[0], [100]])
        if dimension == 2
        else np.array([[0, 0], [0, 100], [100, 0], [100, 100]])
    )
    points = np.array([[z, *xy] for z in depths for xy in lateral]) * 1e-4
    data = dict(
        points=points,
        values=np.repeat(potential, len(lateral)),
        metadata={"dimension": dimension},
    )
    path = tmp_path / "potential.pkl"
    path.write_bytes(pickle.dumps(data))

    class _MeshField(_Field, DevsimField):
        field_segments = DevsimField.field_segments

    field = object.__new__(_MeshField)
    field.axes = axes
    field.read_out_contact = []
    field.set_potential(path)
    # Keep drift uniform so a coarse step straddles the whole gain layer.
    dev = _device(dimension=dimension, max_drift_time_ns=1.0, gain_pair_threshold=1e30)
    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient
    expected = math.expm1(alpha(FIELD, 1, 300.0) * 0.05e-4)
    for dt in (20e-12, 2e-12):
        monkeypatch.setitem(cal_current.delta_t, dimension, dt)
        for diffusion in (False, True):
            seeding.seed_generators(7)
            current = CalCurrent(
                dev, field, [1.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=diffusion
            )
            gain = current.gain_current.hole_system
            assert sum(gain.carriers) == pytest.approx(expected, rel=1e-10)
            assert all(29.9 <= p[0][2] <= 29.95 for p in gain.paths)


def test_device_mobility_model_applies_to_drift_and_timeout() -> None:
    class _DopedField(_Field):
        def get_doping(self, x, y, z):
            return -1.0e17

    duration = 1.0e-12
    sel_mat = Material("Si", mobility_model="Selberherr", avalanche_model="vanOverstraeten")
    reg_mat = Material("Si", mobility_model="Reggiani", avalanche_model="vanOverstraeten")

    def expected_gain(mat: Material) -> float:
        return sum(
            100.0
            * math.expm1(
                mat.cal_coefficient(FIELD, charge, 300.0)
                * mat.cal_mobility(300.0, -1.0e17, charge, FIELD)
                * FIELD
                * duration
            )
            for charge in (-1, 1)
        )

    cur_default = CalCurrent(
        _device(max_drift_time_ns=duration * 1e9, gain_pair_threshold=1e30),
        _DopedField(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )
    cur_reg = CalCurrent(
        _device(mobility_model="Reggiani", max_drift_time_ns=duration * 1e9, gain_pair_threshold=1e30),
        _DopedField(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )

    assert sum(cur_default.gain_current.hole_system.carriers) == pytest.approx(expected_gain(sel_mat), rel=1e-9, abs=0.0)
    assert sum(cur_reg.gain_current.hole_system.carriers) == pytest.approx(expected_gain(reg_mat), rel=1e-9, abs=0.0)
    assert sum(cur_reg.gain_current.hole_system.carriers) != pytest.approx(
        sum(cur_default.gain_current.hole_system.carriers), rel=1e-3
    )

    # Drift displacement also follows Reggiani mobility
    expected_e_dz = reg_mat.cal_mobility(300.0, -1.0e17, -1, FIELD) * FIELD * duration * 1.0e4
    assert 25.0 - cur_reg.electron_system.paths[0][-1][2] == pytest.approx(expected_e_dz, rel=1e-9, abs=0.0)

    # Estimated max_drift_time (without max_drift_time_ns) also uses Reggiani mobility
    reg_dev = _device(mobility_model="Reggiani", has_avalanche=False)
    cur_est = CalCurrent(reg_dev, _DopedField(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    expected_est = max_drift_time_of(reg_dev, _DopedField(), reg_mat.cal_mobility)
    sel_est = max_drift_time_of(_device(has_avalanche=False), _DopedField(), sel_mat.cal_mobility)
    assert cur_est.max_drift_time == pytest.approx(expected_est, rel=1e-12, abs=0.0)
    assert cur_est.max_drift_time != pytest.approx(sel_est, rel=1e-3)


def test_local_gain_raises_on_an_invalid_cell_field() -> None:
    class _InvalidCell(_Field):
        def field_segments(self, start, end):
            yield 0.0, 1.0, (0.0, 0.0, math.nan), (0.0, 0.0, math.nan)

    with pytest.raises(ValueError, match="non-finite field on local gain step"):
        CalCurrent(
            _device(), _InvalidCell(), [1.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False
        )

def _z_axis_um() -> np.ndarray:
    """0 to 50 um, 0.01 um apart from 3.5 to 6.5 um and 0.25 um elsewhere."""
    coarse = np.arange(0.0, 50.0 + 1e-9, 0.25)
    fine = np.arange(3.5, 6.5 + 1e-9, 0.01)
    return np.unique(np.round(np.concatenate([coarse, fine]), 9))


def _solved_field(folder: Path) -> DevsimField:
    """A field along +z on a mesh of depth and x, with the gain layer at
    5 um: electrons from z = 20 um drift to z = 0 and cross the layer."""
    z_um = _z_axis_um()
    z_cm = z_um * 1e-4
    x_cm = np.array([0.0, 25.0, 50.0, 75.0, 100.0]) * 1e-4

    fine_um = np.arange(0.0, 50.0 + 1e-9, 1e-3)
    field = 2e4 + 3.5e5 * np.exp(-0.5 * ((fine_um - 5.0) / 0.3) ** 2)
    potential = -np.concatenate(
        [[0.0], np.cumsum(0.5 * (field[1:] + field[:-1]) * np.diff(fine_um) * 1e-4)]
    )
    potential_at = np.interp(z_um, fine_um, potential)

    points = [[z, x] for z in z_cm for x in x_cm]
    stored = {
        "Potential_57V.pkl": np.repeat(potential_at, len(x_cm)),
        "NetDoping_0V.pkl": np.full(len(points), 1e12),
        "TrappingRate_p_57V.pkl": np.zeros(len(points)),
        "TrappingRate_n_57V.pkl": np.zeros(len(points)),
        "weightingfield/top/Potential_57V.pkl": np.repeat(1 - z_um / 50.0, len(x_cm)),
        "Conductive_57V.pkl": np.zeros(len(points)),
    }
    for name, values in stored.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            pickle.dumps({"points": points, "values": values, "metadata": {"dimension": 2}})
        )
    (folder / "node.json").write_text(json.dumps({"axes": ["z", "x"]}))
    return DevsimField("device", 57, [{"name": "top"}], field_directory=folder)


# The old field lookup reused, for a cell 0.1 um deep and 0.5 um wide, the value
# first read there, so the second track took the first track's field.
def test_a_track_gains_as_much_after_another_track_through_the_same_cells_as_alone(
    tmp_path: Path,
) -> None:
    track = [[10.2, 50.0, 20.0, 0.0]]

    alone = CalCurrent(
        _device(l_x=100.0, l_y=100.0, l_z=50.0, p_x=100.0, p_y=100.0, gain_pair_threshold=1e30),
        _solved_field(tmp_path), [100.0], track, diffusion=False,
    )
    gain = sum(alone.gain_current.hole_system.carriers)

    after_field = _solved_field(tmp_path)
    CalCurrent(
        _device(l_x=100.0, l_y=100.0, l_z=50.0, p_x=100.0, p_y=100.0, gain_pair_threshold=1e30),
        after_field, [100.0], [[10.4, 50.0, 20.05, 0.0]], diffusion=False,
    )
    after = CalCurrent(
        _device(l_x=100.0, l_y=100.0, l_z=50.0, p_x=100.0, p_y=100.0, gain_pair_threshold=1e30),
        after_field, [100.0], track, diffusion=False,
    )

    assert sum(after.gain_current.hole_system.carriers) == pytest.approx(gain, rel=1e-12, abs=0)
    assert gain / 100.0 > 0.8


def _tetrahedral_field(folder: Path, points_um, potential) -> DevsimField:
    data = dict(
        points=np.asarray(points_um, dtype=float) * 1e-4,
        values=np.asarray(potential, dtype=float),
        elements=np.array([[0, 1, 2, 3], [0, 1, 2, 4]]),
        metadata={"dimension": 3},
    )
    path = folder / "Potential_57V.pkl"
    path.write_bytes(pickle.dumps(data))
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 57, ("x", "y", "z")
    field.set_potential(path)
    return field


def _gain_along_z(field, charge, z_um, steps):
    """The gain pairs of one carrier of `charge` moving along x = y = 1 um
    from z_um[0] to z_um[1] in `steps` equal steps."""
    path = np.linspace([1.0, 1.0, z_um[0], 0.0], [1.0, 1.0, z_um[1], 1e-11], steps + 1)
    carriers = SimpleNamespace(paths=[path], carriers=[charge], remaining=[None])
    current = SimpleNamespace(
        electron_system=carriers if charge < 0 else None,
        hole_system=carriers if charge > 0 else None,
        gain_clusters_before=0,
    )
    device = _device(gain_pair_threshold=1e30, gain_max_carriers=50000)
    starts: list[tuple[float, ...]] = []
    pairs: list[float] = []
    cal_current.CalCurrentGain._build_local_gain_carriers(
        object.__new__(cal_current.CalCurrentGain),
        device,
        field,
        current,
        starts,
        pairs,
    )
    return sum(pairs)


def _expected_gain(field, charge, z_um):
    """expm1 of the integral of alpha(|E|) max(0, q dz E_z / |E|) along the
    path, by adaptive quadrature of the field read point by point."""
    from scipy.integrate import quad

    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient
    heading = math.copysign(1.0, z_um[1] - z_um[0])

    def integrand(z):
        e = np.asarray(field.get_e_field(1.0, 1.0, z))
        size = float(np.linalg.norm(e))
        along = max(0.0, charge * heading * e[2] / size) if size else 0.0
        return alpha(size, charge, 300.0) * along if along else 0.0

    integral, _ = quad(
        integrand, min(z_um), max(z_um), epsabs=0, epsrel=1e-13, limit=400
    )
    return math.expm1(integral * 1e-4)


def test_the_gain_through_cells_of_a_recovered_field_does_not_depend_on_the_step(
    tmp_path: Path,
) -> None:
    # two tetrahedra about the face z = 1 um, of fields 100 and 400 kV/cm
    # recovered to one that grows from 100 to 400 kV/cm across them
    points = np.array(
        [[0, 0, 1], [2, 0, 1], [1, 2, 1], [1, 1, 0], [1, 1, 2]], dtype=float
    )
    field = _tetrahedral_field(
        tmp_path, points, -25 * (points[:, 2] - 1) - 15 * (points[:, 2] - 1) ** 2
    )
    gains = [_gain_along_z(field, 1.0, (0.0, 2.0), steps) for steps in (1, 2, 4, 8, 64)]
    assert gains == pytest.approx(
        [_expected_gain(field, 1.0, (0.0, 2.0))] * 5, rel=1e-9
    )


def test_only_the_part_of_a_cell_where_the_carrier_runs_with_its_force_gains(
    tmp_path: Path,
) -> None:
    # One tetrahedron from z = 0 to 10 um whose recovered E_z rises from
    # -600 to 600 kV/cm: an electron moving to +z gains only below 5 um.
    points = np.array(
        [[0, 0, 10], [2, 0, 10], [1, 2, 10], [1, 1, 0], [51, 1, 20]], dtype=float
    )
    field = _tetrahedral_field(tmp_path, points, [0.0, 0.0, 0.0, -600.0, -1800.0])
    assert [
        field.get_e_field(1.0, 1.0, z)[2] for z in (0.0, 5.0, 10.0)
    ] == pytest.approx([-6e5, 0.0, 6e5], abs=1e-6)
    expected = _expected_gain(field, -1.0, (0.0, 10.0))
    assert expected == pytest.approx(_expected_gain(field, -1.0, (0.0, 5.0)), rel=1e-12)
    gains = [
        _gain_along_z(field, -1.0, (0.0, 10.0), steps) for steps in (1, 2, 4, 8, 64)
    ]
    # eight Gauss-Legendre points on the half where it gains, in each step
    assert gains[0] == pytest.approx(expected, rel=2e-4)
    assert gains[2:] == pytest.approx([expected] * 3, rel=2e-6)
    # above 5 um the field pushes it back: it gains nothing there
    assert _gain_along_z(field, -1.0, (5.0, 10.0), 4) == 0.0


@pytest.mark.parametrize("steps", [1, 3])
@pytest.mark.parametrize("slices", [1, 4])
def test_the_gain_pairs_start_where_the_carrier_runs_with_its_force(
    tmp_path: Path, steps: int, slices: int
) -> None:
    # One tetrahedron from z = 0 to 0.1 um whose recovered E_z rises from
    # -300 to 600 kV/cm, zero at z = 0.1/3 um: an electron moving to +z in
    # 1 ps gains only below that depth, before t = 1/3 ps, and its pairs
    # start there, not on the part of the step where the field pushes back.
    field = _tetrahedral_field(
        tmp_path,
        [[0, 0, 0.1], [2, 0, 0.1], [1, 2, 0.1], [1, 1, 0], [51, 1, 0.2]],
        [0.0, 0.0, 0.0, -3.0, -15.0],
    )
    device = _device(local_gain_emit_slices=slices)
    assert field.check_breakdown(device) < 1
    path = np.linspace([1.0, 1.0, 0.0, 0.0], [1.0, 1.0, 0.1, 1e-12], steps + 1)
    carriers = SimpleNamespace(paths=[path], carriers=[-1.0], remaining=[None])
    current = SimpleNamespace(electron_system=carriers, hole_system=None, gain_clusters_before=0)
    starts: list[tuple[float, ...]] = []
    pairs: list[float] = []
    cal_current.CalCurrentGain._build_local_gain_carriers(
        object.__new__(cal_current.CalCurrentGain), device, field, current, starts, pairs
    )
    # eight Gauss-Legendre points on the part that gains, against adaptive
    # quadrature of the field read point by point
    assert sum(pairs) == pytest.approx(_expected_gain(field, -1.0, (0.0, 0.1)), rel=5e-6)
    assert sum(pairs) == pytest.approx(0.006404737103, rel=1e-9)
    assert len(starts) == slices
    for x, y, z, t in starts:
        assert z < 0.1 / 3 and t < 1e-12 / 3
        assert field.get_e_field(x, y, z)[2] < 0
