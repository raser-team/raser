"""Primary drift against dense binning and analytic charge integrals."""

import tracemalloc
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current import cal_current
from raser.core.current.cal_current import CalCurrent, spread_over_bins, write_induced_currents
from raser.core.current.currents import read_sparse_currents
from raser.core.current.drift import Drifted, e0, induced_charges
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.device.geometry import Placement

PITCH_UM = 25.0
DEPTH_UM = 150.0
X_GUARD_UM = 10.0
Y_GUARD_UM = 20.0


class _ConstantMobility:
    """With the uniform 10 kV/cm field, both carriers drift at 100 um/ns."""

    def __init__(self, material, *, mobility_model=None, avalanche_model=None):
        pass

    def cal_mobility(self, temperature, doping, carriers, field):
        return 1000.0


class _PixelField:
    cells_either_side = 1
    placement = Placement(("z",))

    def get_e_field(self, x, y, z):
        return 0.0, 0.0, 1e4

    def get_doping(self, x, y, z):
        return 0.0

    def get_conductive(self, x, y, z):
        return False

    def get_w_p(self, x, y, z, electrode, offset=(0.0, 0.0)):
        x, y = x - offset[0], y - offset[1]
        center = 1.5 * PITCH_UM
        weight = np.exp(
            -0.5 * (((x - center) / PITCH_UM) ** 2 + ((y - center) / PITCH_UM) ** 2)
        )
        return weight * (1.0 - z / DEPTH_UM)


class _SlabField(_PixelField):
    cells_either_side = 0

    def get_w_p(self, x, y, z, electrode, offset=(0.0, 0.0)):
        return 1.0 - z / DEPTH_UM


class _LowField(_PixelField):
    def get_e_field(self, x, y, z):
        return 0.0, 0.0, 0.0


class _FlatWeightingField(_PixelField):
    def get_w_p(self, x, y, z, electrode, offset=(0.0, 0.0)):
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
        device, field, [80.0, 120.0], positions, diffusion=False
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
        def get_e_field(self, x, y, z):
            return 1e4, 0.0, 1e4

    device = _device(4, 3, y_span=0)
    current = CalCurrent(
        device,
        _ObliqueField(),
        [80.0],
        [(47.75, 57.5, 75.0, 0.0)],
        diffusion=False,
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
        device, field, pairs, positions, diffusion=False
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
    assert peak < 2 * 1024**2


class _GainPixelField(_PixelField):
    """A planar gain of 3 at 1 um depth for the electrons of an oblique drift."""

    axes = ("z",)

    def get_e_field(self, x, y, z):
        return 0.7e4, -0.4e4, 1e4

    def planar_gain(self, my_d):
        return 3.0

    def planar_gain_at(self, my_d, z):
        return 3.0

    def planar_gain_depth(self, my_d):
        return 1.0

    def planar_gain_carrier(self, my_d):
        return -1


def test_gain_only_electrodes_join_the_sparse_rows() -> None:
    # the electrons end 4 pixels along x and 2 along y from where they
    # start, and the gain pairs start there
    device = SimpleNamespace(**{**vars(_device(9, 5)), "has_avalanche": True})
    field = _GainPixelField()
    current = CalCurrent(
        device, field, [100.0], [(200.0, 60.0, 140.25, 0.0)], diffusion=False
    )

    gain = current.gain_current
    primary = _dense_reference(current, device, field, current.hole_system) + _dense_reference(
        current, device, field, current.electron_system
    )
    gain_bins = _dense_reference(current, device, field, gain.hole_system) + _dense_reference(
        current, device, field, gain.electron_system
    )
    total = primary + gain_bins
    only_gain = np.flatnonzero(np.any(gain_bins, axis=1) & ~np.any(primary, axis=1))
    assert len(only_gain) > 0
    np.testing.assert_array_equal(gain.hole_bins + gain.electron_bins, gain_bins)
    np.testing.assert_array_equal(current.sparse_index, np.flatnonzero(np.any(total, axis=1)))
    np.testing.assert_array_equal(current.current, total[:, 1:-1])
    np.testing.assert_allclose(
        current.charge[only_gain], gain_bins[only_gain].sum(axis=1) * current.t_bin, rtol=1e-14, atol=0
    )


def test_electrodes_only_the_electrons_induce_on_keep_their_rows() -> None:
    # holes made on the top face leave at once; the electrons cross the
    # device, in steps that do not end on the bottom face
    class _SlowerField(_PixelField):
        def get_e_field(self, x, y, z):
            return 0.0, 0.0, 0.97e4

    device = _device(4, 3)
    field = _SlowerField()
    current = CalCurrent(
        device, field, [50.0], [(47.75, 57.5, DEPTH_UM, 0.0)], diffusion=False
    )

    electrons = _dense_reference(current, device, field, current.electron_system)
    assert not np.any(current.hole_current)
    assert len(current.sparse_index) == 9
    np.testing.assert_array_equal(current.sparse_index, np.flatnonzero(np.any(electrons, axis=1)))
    np.testing.assert_array_equal(current.electron_current, electrons[:, 1:-1])
    np.testing.assert_array_equal(current.charge, electrons.sum(axis=1) * current.t_bin)


def test_induced_currents_of_a_large_array_are_written_sparse(tmp_path, monkeypatch) -> None:
    device = SimpleNamespace(**{**vars(_device(386, 1535)), "is_strip": False, "is_pixel": True})
    x = X_GUARD_UM + 200.5 * PITCH_UM
    y = Y_GUARD_UM + 760.5 * PITCH_UM
    events = [
        EventDeposits(event, ["d"], [x + shift], [y], [50.25], [0.0], [0.01], pairs=[100.0])
        for event, shift in ((3, 0.0), (8, 2 * PITCH_UM))
    ]
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(2, {}, "any", None, events))
    zeros = np.zeros

    def reject_dense_zeros(shape, *args, **kwargs):
        assert not (isinstance(shape, tuple) and shape[:1] == (device.read_ele_num,))
        return zeros(shape, *args, **kwargs)

    monkeypatch.setattr(cal_current.np, "zeros", reject_dense_zeros)
    write_induced_currents(str(tmp_path / "deposit.h5"), str(tmp_path / "current.h5"), device, _PixelField())
    monkeypatch.undo()

    written = read_sparse_currents(str(tmp_path / "current.h5"))
    assert written.n_electrodes == device.read_ele_num
    assert [event.event for event in written.events] == [3, 8]
    for event, shift in zip(written.events, (0, 2)):
        centre = (200 + shift) * device.y_ele_num + 760
        assert len(event.index) == 9 and centre in event.index
        assert event.charge.sum() < 0
        np.testing.assert_allclose(event.current.sum(axis=1) * written.dt, event.charge, rtol=1e-12, atol=0)
    np.testing.assert_array_equal(written.events[1].index - written.events[0].index, 2 * device.y_ele_num)


# Deliberate changes, each red: the raise of a detector no deposit lies in put
# back; the file written only with its first event.
def test_a_detector_no_deposit_lies_in_gets_a_file_of_its_electrodes_without_events(tmp_path) -> None:
    device = SimpleNamespace(**{**vars(_device(4, 3)), "is_strip": False, "is_pixel": True})
    x, y = X_GUARD_UM + 1.5 * PITCH_UM, Y_GUARD_UM + 1.5 * PITCH_UM
    events = [EventDeposits(3, ["d"], [x], [y], [50.25], [0.0], [0.01], pairs=[100.0])]
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(1, {}, "any", None, events))

    write_induced_currents(str(tmp_path / "deposit.h5"), str(tmp_path / "current.h5"), device, None, detector="e")

    written = read_sparse_currents(str(tmp_path / "current.h5"))
    assert written.n_electrodes == 12
    assert written.events == []


def test_a_batch_that_fails_on_a_later_event_leaves_the_earlier_currents(tmp_path) -> None:
    device = SimpleNamespace(**{**vars(_device(4, 3)), "is_strip": False, "is_pixel": True})
    x, y = X_GUARD_UM + 1.5 * PITCH_UM, Y_GUARD_UM + 1.5 * PITCH_UM
    events = [
        EventDeposits(3, ["d"], [x], [y], [50.25], [0.0], [0.01], pairs=[100.0]),
        # the drift of the later event fails: it has a step start without y and z
        EventDeposits(8, ["d"], [x], [y], [50.25], [0.0], [0.01], pairs=[100.0], x_start=[x]),
    ]
    # the caller hands both events over itself; the file holds the first only
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(2, {}, "any", None, events[:1]))
    currents = tmp_path / "current.h5"
    currents.write_bytes(b"an earlier run")

    with pytest.raises(ValueError, match="event 8 has some step starts"):
        write_induced_currents(str(tmp_path / "deposit.h5"), str(currents), device, _PixelField(), events=events)

    assert currents.read_bytes() == b"an earlier run"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["current.h5", "deposit.h5"]


def test_a_failed_batch_drawn_beside_its_currents_removes_only_old_pictures(tmp_path, monkeypatch) -> None:
    # the pictures go where the currents are, and the currents file and the
    # file an interrupted write left are named like the pictures
    device = SimpleNamespace(**{**vars(_device(4, 3)), "is_strip": False, "is_pixel": True})
    x, y = X_GUARD_UM + 1.5 * PITCH_UM, Y_GUARD_UM + 1.5 * PITCH_UM
    events = [EventDeposits(event, ["d"], [x], [y], [50.25], [0.0], [0.01], pairs=[100.0]) for event in (3, 8)]
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(2, {}, "any", None, events))
    for name in ("current_run.h5", "current_run.h5.partial", "current_7.png", "drift_path_7.root"):
        (tmp_path / name).write_bytes(b"an earlier run")
    monkeypatch.setattr("raser.core.current.draw_drift_path.draw_drift_path", lambda *args: None)

    def fail(*args):
        raise ValueError("the picture of the first event cannot be drawn")

    monkeypatch.setattr(CalCurrent, "draw_currents", fail)

    with pytest.raises(ValueError, match="cannot be drawn"):
        write_induced_currents(
            str(tmp_path / "deposit.h5"), str(tmp_path / "current_run.h5"), device, _PixelField(),
            plots=1, plot_path=str(tmp_path),
        )

    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "current_run.h5", "current_run.h5.partial", "deposit.h5"
    ]
    for name in ("current_run.h5", "current_run.h5.partial"):
        assert (tmp_path / name).read_bytes() == b"an earlier run"


def test_the_pictures_drawn_from_the_sparse_rows_are_those_of_every_electrode(tmp_path) -> None:
    from raser.core.current import draw

    # the gain pairs land on electrodes the primary carriers never reach
    device = SimpleNamespace(**{**vars(_device(9, 5)), "has_avalanche": True})
    current = CalCurrent(
        device, _GainPixelField(), [100.0], [(200.0, 60.0, 140.25, 0.0)], diffusion=False
    )
    gain = current.gain_current
    assert len(current.sparse_index) < device.read_ele_num

    current.draw_currents(str(tmp_path / "sparse"), 2)
    current.charge_collection_pixel(str(tmp_path / "sparse"), 2)
    draw.draw_currents(
        str(tmp_path / "dense"), 2, current.t_start, (current.t_end - current.t_start) / current.n_bin,
        current.current, current.hole_current, current.electron_current,
        gain.hole_bins[:, 1:-1], gain.electron_bins[:, 1:-1],
    )
    draw.charge_collection_pixel(
        str(tmp_path / "dense"), 2, current.charge, device.l_x, device.l_y,
        device.x_ele_num, device.y_ele_num, device.p_x, device.p_y,
    )

    sparse = sorted(path.name for path in (tmp_path / "sparse").iterdir())
    assert sparse == sorted(path.name for path in (tmp_path / "dense").iterdir())
    drawn = {f"current_2_electrode_{number + 1}.png" for number in current.sparse_index}
    assert drawn <= set(sparse) and "charge_per_electrode_2.png" in sparse
    # a pdf carries the time it was made; the pixels of a png do not
    for name in (name for name in sparse if name.endswith(".png")):
        assert (tmp_path / "sparse" / name).read_bytes() == (tmp_path / "dense" / name).read_bytes(), name


def test_a_large_array_is_drawn_without_rows_for_every_electrode(tmp_path, monkeypatch) -> None:
    device = SimpleNamespace(**{**vars(_device(386, 1535)), "is_strip": False, "is_pixel": True})
    x = X_GUARD_UM + 200.5 * PITCH_UM
    y = Y_GUARD_UM + 760.5 * PITCH_UM
    events = [EventDeposits(3, ["d"], [x], [y], [50.25], [0.0], [0.01], pairs=[100.0])]
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(1, {}, "any", None, events))
    zeros = np.zeros

    def reject_dense_zeros(shape, *args, **kwargs):
        assert not (isinstance(shape, tuple) and shape[:1] == (device.read_ele_num,))
        return zeros(shape, *args, **kwargs)

    monkeypatch.setattr(cal_current.np, "zeros", reject_dense_zeros)
    write_induced_currents(
        str(tmp_path / "deposit.h5"), str(tmp_path / "current.h5"), device, _PixelField(),
        plots=1, plot_path=str(tmp_path / "plots"),
    )
    monkeypatch.undo()

    (event,) = read_sparse_currents(str(tmp_path / "current.h5")).events
    drawn = sorted(path.name for path in (tmp_path / "plots").glob("current_3_*.png"))
    assert drawn == sorted(f"current_3_electrode_{number + 1}.png" for number in event.index)
    assert (tmp_path / "plots" / "charge_per_electrode_3.png").exists()
