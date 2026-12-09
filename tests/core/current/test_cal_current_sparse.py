"""Primary drift against dense binning and analytic charge integrals."""

import tracemalloc
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current import cal_current
from raser.core.current.cal_current import CalCurrent, spread_over_bins
from raser.core.current.drift import Drifted, e0, induced_charges

PITCH_UM = 25.0
DEPTH_UM = 150.0
X_GUARD_UM = 10.0
Y_GUARD_UM = 20.0


class _ConstantMobility:
    """With the uniform 10 kV/cm field, both carriers drift at 100 um/ns."""

    def __init__(self, material, *, mobility_model=None):
        pass

    def cal_mobility(self, temperature, doping, carriers, field):
        return 1000.0


class _PixelField:
    cells_either_side = 1

    def get_e_field_cached(self, x, y, z):
        return 0.0, 0.0, 1e4

    def get_doping_cached(self, x, y, z):
        return 0.0

    def get_conductive(self, x, y, z):
        return False

    def get_w_p(self, x, y, z, electrode):
        center = 1.5 * PITCH_UM
        weight = np.exp(
            -0.5 * (((x - center) / PITCH_UM) ** 2 + ((y - center) / PITCH_UM) ** 2)
        )
        return weight * (1.0 - z / DEPTH_UM)


class _SlabField(_PixelField):
    cells_either_side = 0

    def get_w_p(self, x, y, z, electrode):
        return 1.0 - z / DEPTH_UM


class _LowField(_PixelField):
    def get_e_field_cached(self, x, y, z):
        return 0.0, 0.0, 0.0


class _FlatWeightingField(_PixelField):
    def get_w_p(self, x, y, z, electrode):
        return 0.0


def _device(nx: int, ny: int, y_span: int = 1) -> SimpleNamespace:
    return SimpleNamespace(
        dimension=3,
        is_plugin=lambda: False,
        material="Si",
        mobility_model=None,
        temperature=300.0,
        l_x=nx * PITCH_UM + 2 * X_GUARD_UM,
        l_y=ny * PITCH_UM + 2 * Y_GUARD_UM,
        l_z=DEPTH_UM,
        p_x=PITCH_UM,
        p_y=PITCH_UM,
        x_ele_num=nx,
        y_ele_num=ny,
        read_ele_num=nx * ny,
        read_out_contact=[{"name": "top", "y_span": y_span}],
        irradiation_model=None,
        det_model="pixel",
        max_drift_time_ns=10.0,
        has_avalanche=False,
    )


@pytest.fixture(autouse=True)
def constant_mobility(monkeypatch):
    monkeypatch.setattr(cal_current, "Material", _ConstantMobility)


def _dense_reference(current, device, field, system) -> np.ndarray:
    """The original accumulation order into an all-electrode matrix."""
    bins = np.zeros((device.read_ele_num, current.n_bin + 2))
    width = (current.t_end - current.t_start) / current.n_bin
    for carriers, path in zip(system.carriers, system.paths):
        for index, in_field, offset in current.electrodes_near(
            *path[0, :2], device, field
        ):
            charges = induced_charges(path, carriers, field, in_field, offset)
            for charge, start, end in zip(charges, path[:-1, 3], path[1:, 3]):
                spread_over_bins(
                    bins[index],
                    charge / current.t_bin,
                    start,
                    end,
                    current.t_start,
                    width,
                )
    return bins


def test_primary_sparse_bins_match_dense_accumulation() -> None:
    device = _device(10, 12)
    field = _PixelField()
    positions = [(127.0, 151.0, 35.125, 0.0), (116.0, 155.0, 70.25, 3e-12)]
    current = CalCurrent(
        device, field, [80.0, 120.0], positions, diffusion=False, build_histograms=False
    )

    holes = _dense_reference(current, device, field, current.hole_system)
    electrons = _dense_reference(current, device, field, current.electron_system)
    total = holes + electrons
    charge = total.sum(axis=1) * current.t_bin
    indices = np.flatnonzero(np.any(total, axis=1))
    assert 0 < len(indices) < device.read_ele_num
    np.testing.assert_array_equal(current.hole_current, holes[:, 1:-1])
    np.testing.assert_array_equal(current.electron_current, electrons[:, 1:-1])
    np.testing.assert_array_equal(current.current, total[:, 1:-1])
    np.testing.assert_array_equal(current.charge, charge)
    np.testing.assert_array_equal(current.sparse_index, indices)
    np.testing.assert_array_equal(current.sparse_current, total[indices, 1:-1])
    np.testing.assert_array_equal(current.sparse_charge, charge[indices])
    np.testing.assert_allclose(
        current.sparse_current.sum(axis=1) * current.t_bin,
        charge[indices],
        rtol=1e-14,
        atol=0,
    )


def test_partial_first_and_last_bin_charge() -> None:
    current = object.__new__(CalCurrent)
    current.read_out_contact = [{"name": "top"}]
    current.read_ele_num = 1
    current.t_start = 0.0
    current.t_end = 3.0
    current.t_bin = 1.0
    current.n_bin = 3
    path = np.array([[20.0, 30.0, 0.0, 0.25], [20.0, 30.0, DEPTH_UM, 2.5]])
    system = Drifted([9.0 / e0], [path], ["left_device"], [None])

    bins = current.binned_sparse(_device(1, 1, y_span=0), _SlabField(), system)
    # The step overlaps the bins for 3/4, 1 and 1/2 s of its 9/4 s duration.
    np.testing.assert_array_equal(bins[0], [0.0, -3.0, -4.0, -2.0, 0.0])
    assert bins[0].sum() * current.t_bin == -9.0


def test_crossing_pixel_boundary_keeps_the_start_neighborhood() -> None:
    class _ObliqueField(_SlabField):
        def get_e_field_cached(self, x, y, z):
            return 1e4, 0.0, 1e4

    device = _device(4, 3, y_span=0)
    current = CalCurrent(
        device,
        _ObliqueField(),
        [80.0],
        [(47.75, 57.5, 75.0, 0.0)],
        diffusion=False,
        build_histograms=False,
    )

    assert current.hole_system.paths[0][-1, 0] == device.l_x
    assert current.electron_system.paths[0][-1, 0] == 0.0
    np.testing.assert_array_equal(current.sparse_index, [1 * device.y_ele_num + 1])
    # Neither carrier reaches a z face. The difference in final depths is l_x.
    np.testing.assert_allclose(
        current.sparse_charge, [-80.0 * e0 * device.l_x / DEPTH_UM], rtol=1e-14, atol=0
    )


def test_centered_array_far_edges_and_guard_deposits() -> None:
    device = _device(4, 3, y_span=0)
    last_x = X_GUARD_UM + device.x_ele_num * PITCH_UM
    last_y = Y_GUARD_UM + device.y_ele_num * PITCH_UM
    positions = [
        (X_GUARD_UM, Y_GUARD_UM, 75.125, 0.0),
        (last_x, last_y, 75.125, 0.0),
        (np.nextafter(last_x, np.inf), last_y, 75.125, 0.0),
        (last_x, np.nextafter(last_y, np.inf), 75.125, 0.0),
        (np.nextafter(X_GUARD_UM, 0.0), Y_GUARD_UM, 75.125, 0.0),
    ]
    current = CalCurrent(
        device,
        _SlabField(),
        [2.0, 3.0, 4.0, 5.0, 6.0],
        positions,
        diffusion=False,
        build_histograms=False,
    )

    assert current.pairs == 20.0
    assert current.sensitive_pairs == 5.0
    np.testing.assert_array_equal(current.sparse_index, [0, device.read_ele_num - 1])
    np.testing.assert_allclose(
        current.sparse_charge, -np.array([2.0, 3.0]) * e0, rtol=1e-14, atol=0
    )


@pytest.mark.parametrize(
    "case", ["no_deposits", "guard", "no_motion", "no_induction", "no_electrodes"]
)
def test_empty_sparse_results(case) -> None:
    device = _device(0 if case == "no_electrodes" else 4, 3)
    pairs = [] if case == "no_deposits" else [10.0]
    x = 0.0 if case == "guard" else 20.0
    positions = [(x, 30.0, 75.125, 0.0)] if pairs else []
    fields = {"no_motion": _LowField, "no_induction": _FlatWeightingField}
    field = fields.get(case, _PixelField)()
    current = CalCurrent(
        device, field, pairs, positions, diffusion=False, build_histograms=False
    )

    assert current.sensitive_pairs == (
        10.0 if case in {"no_motion", "no_induction"} else 0.0
    )
    assert (current.n_bin > 1) == (case == "no_induction")
    assert current.sparse_index.dtype == np.int64
    assert current.sparse_index.shape == current.sparse_charge.shape == (0,)
    assert current.sparse_current.shape == (0, current.n_bin)
    assert current.current.shape == (device.read_ele_num, current.n_bin)
    assert current.charge.shape == (device.read_ele_num,)
    assert not np.any(current.current)
    assert not np.any(current.charge)


def test_large_array_allocates_rows_only_for_nine_electrodes(monkeypatch) -> None:
    device = _device(386, 1535)
    ix, iy = 200, 760
    x = X_GUARD_UM + (ix + 0.5) * PITCH_UM
    y = Y_GUARD_UM + (iy + 0.5) * PITCH_UM
    zeros = np.zeros

    def reject_dense_zeros(shape, *args, **kwargs):
        assert not (isinstance(shape, tuple) and shape[0] == device.read_ele_num)
        return zeros(shape, *args, **kwargs)

    monkeypatch.setattr(cal_current.np, "zeros", reject_dense_zeros)
    tracemalloc.start()
    try:
        current = CalCurrent(
            device,
            _PixelField(),
            [100.0],
            [(x, y, 50.25, 0.0)],
            diffusion=False,
            keep_drift_paths=False,
            build_histograms=False,
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    indices = [
        (ix + dx) * device.y_ele_num + iy + dy for dx in (-1, 0, 1) for dy in (-1, 0, 1)
    ]
    weights = np.exp(-0.5 * np.array([2, 1, 2, 1, 0, 1, 2, 1, 2]))
    np.testing.assert_array_equal(current.sparse_index, indices)
    np.testing.assert_allclose(
        current.sparse_charge, -100.0 * e0 * weights, rtol=1e-14, atol=0
    )
    assert current.sparse_current.shape == (9, current.n_bin)
    assert not hasattr(current, "sum_cu")
    assert peak < 2 * 1024**2
