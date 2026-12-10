"""The share of a laser pulse in each time bin, which the currents are convolved with."""

import math

import h5py
import numpy as np
import pytest

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from raser.core.current import cal_current
from raser.core.current.cal_current import CalCurrent, CalCurrentLaser, pulse_in_bins, write_laser_deposit_currents
from raser.core.current.currents import read_sparse_currents
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits

sys.path.insert(0, str(Path(__file__).parent))
from test_current_gain_time_axis import _lgad, _UniformField  # noqa: E402
from test_current_local_gain import _device as _local_gain_device, _Field as _LocalGainField  # noqa: E402


def _gaussian(fwhm):
    sigma = fwhm / (2 * math.sqrt(2 * math.log(2)))
    return lambda t: np.exp(-(t**2) / (2 * sigma**2)) / (math.sqrt(2 * math.pi) * sigma), sigma


def test_a_pulse_much_shorter_than_a_bin_lies_whole_in_the_bin_of_its_middle() -> None:
    # 60 fs in bins of 5 ps: sampled at the middle of the bin it would give 78
    pulse, _ = _gaussian(60e-15)

    shares = pulse_in_bins(pulse, 60e-15, 100, 5e-12)

    assert shares[99] == pytest.approx(1.0, rel=1e-6)
    assert shares.sum() == pytest.approx(1.0, rel=1e-6)


def test_a_pulse_wider_than_a_bin_shares_as_the_integral_of_its_gaussian() -> None:
    # 8 ps in bins of 5 ps: sampled at the middle of each bin it would be
    # 7 % too high in the middle bin
    pulse, sigma = _gaussian(8e-12)

    shares = pulse_in_bins(pulse, 8e-12, 100, 5e-12)

    def below(t):
        return 0.5 * (1 + math.erf(t / (math.sqrt(2) * sigma)))

    for k in (0, 1, 2):
        assert shares[99 + k] == pytest.approx(below((k + 0.5) * 5e-12) - below((k - 0.5) * 5e-12), rel=1e-2)
    assert shares.sum() == pytest.approx(1.0, rel=1e-6)


def test_the_current_of_a_laser_pulse_is_spread_over_the_pulse_and_keeps_its_charge() -> None:
    # pairs made by a pulse of 100 ps FWHM centred on t = 0: each part of the
    # current of pairs made at once comes earlier or later by the width of the
    # pulse. The window opens and closes the reach of the pulse beyond the
    # drift, so the whole charge stays in it, and the charge before 50 ps is
    # that of each bin of the current made at once times the chance that the
    # pulse moved it to before 50 ps
    pulse, sigma = _gaussian(100e-12)
    laser = SimpleNamespace(
        ionized_pairs=[100.0], track_position=[[50.0, 50.0, 25.0, 0.0]],
        timePulse=pulse, temporal_FWHM=100e-12,
    )
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})

    spread = CalCurrentLaser(device, _UniformField(), laser, diffusion=False)
    at_once = CalCurrent(device, _UniformField(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)

    times = spread.t_start + (np.arange(spread.n_bin) + 0.5) * spread.t_bin
    collected = spread.current[0].sum() * spread.t_bin
    early = spread.current[0][times < 50e-12].sum() * spread.t_bin

    def below(t):
        return 0.5 * (1 + math.erf(t / (math.sqrt(2) * sigma)))

    at_once_times = at_once.t_start + (np.arange(at_once.n_bin) + 0.5) * at_once.t_bin
    chance = np.array([below(50e-12 - t) for t in at_once_times])
    expected = (at_once.current[0] * chance).sum() * at_once.t_bin
    assert spread.t_start < at_once.t_start
    assert collected == pytest.approx(at_once.current[0].sum() * at_once.t_bin, rel=1e-6, abs=0)
    assert early == pytest.approx(expected, rel=0.03, abs=0)
    assert early / collected > 1e-3


def test_the_sparse_rows_of_a_laser_current_are_convolved_as_the_dense_ones() -> None:
    pulse, _ = _gaussian(100e-12)
    laser = SimpleNamespace(
        ionized_pairs=[100.0], track_position=[[50.0, 50.0, 25.0, 0.0]],
        timePulse=pulse, temporal_FWHM=100e-12,
    )
    spread = CalCurrentLaser(_lgad(), _UniformField(), laser, diffusion=False, build_histograms=False)

    at_once = CalCurrent(_lgad(), _UniformField(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    assert np.array_equal(spread.current[spread.sparse_index], spread.sparse_current)
    assert np.array_equal(spread.charge[spread.sparse_index], spread.sparse_charge)
    assert abs(spread.sparse_current).max() < 0.9 * abs(at_once.sparse_current).max()
    assert spread.sparse_current.sum() * spread.t_bin == pytest.approx(spread.sparse_charge[0], rel=1e-6, abs=0)
    gain = spread.gain_current
    np.testing.assert_allclose(
        spread.current,
        spread.hole_current + spread.electron_current + gain.hole_bins[:, 1:-1] + gain.electron_bins[:, 1:-1],
        rtol=1e-12,
        atol=0,
    )


def _laser_deposits(path, widths, pairs, event=0):
    count = len(widths)
    write_deposits(
        str(path),
        Deposits(1, {}, "any", None, [EventDeposits(
            event, ["Device"] * count, [50.0] * count, [50.0] * count, [25.0] * count, [0.0] * count,
            [0.0] * count, pairs=pairs, t_fwhm=widths,
        )]),
    )


def _reference(width, pairs):
    pulse, _ = _gaussian(width)
    laser = SimpleNamespace(
        ionized_pairs=[pairs], track_position=[[50.0, 50.0, 25.0, 0.0]], timePulse=pulse, temporal_FWHM=width,
    )
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})
    return CalCurrentLaser(device, _UniformField(), laser, diffusion=False, build_histograms=False)


def test_each_width_of_the_deposits_is_the_width_of_its_pulse(tmp_path) -> None:
    # one photon groups of 400 ps and two photon groups of 400 / sqrt(2) ps
    narrow = 400e-12 / math.sqrt(2)
    _laser_deposits(tmp_path / "deposit.h5", [400e-12, narrow, narrow], [60.0, 30.0, 10.0])
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})

    write_laser_deposit_currents(str(tmp_path / "deposit.h5"), str(tmp_path / "current.h5"), device, _UniformField())

    (event,) = read_sparse_currents(str(tmp_path / "current.h5")).events
    wide, tpa, nominal = _reference(400e-12, 60.0), _reference(narrow, 40.0), _reference(400e-12, 40.0)
    expected = np.zeros(event.count)
    for part in (wide, tpa):
        offset = round((part.t_start - event.t0) / part.t_bin)
        expected[offset:offset + part.n_bin] += part.sparse_current[0]
    assert event.event == 0 and event.pairs == 100.0
    np.testing.assert_allclose(event.current[0], expected, rtol=1e-12, atol=1e-12 * abs(expected).max())
    assert event.charge[0] == pytest.approx(wide.sparse_charge[0] + tpa.sparse_charge[0], rel=1e-12, abs=0)
    # the two photon current at its own width peaks 18 % above the nominal width
    assert abs(tpa.sparse_current).max() > 1.15 * abs(nominal.sparse_current).max()


@pytest.mark.parametrize(
    "case, reason",
    [
        ("event 42", "one event, 0"),
        ("zero width", "t_fwhm must be positive and finite"),
        ("no width", "values of t_fwhm"),
    ],
)
def test_a_laser_deposit_file_out_of_contract_leaves_the_currents(tmp_path, case, reason) -> None:
    deposits = tmp_path / "deposit.h5"
    if case == "no width":
        write_deposits(
            str(deposits),
            Deposits(1, {}, "any", None, [EventDeposits(0, ["Device"], [50.0], [50.0], [25.0], [0.0], [0.0], pairs=[1.0])]),
        )
    else:
        _laser_deposits(deposits, [0.0 if case == "zero width" else 1e-10], [1.0], 42 if case == "event 42" else 0)
    currents = tmp_path / "current.h5"
    currents.write_text("an earlier run")
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})

    with pytest.raises(ValueError, match=reason) as error:
        write_laser_deposit_currents(str(deposits), str(currents), device, _UniformField())

    assert str(deposits) in str(error.value)
    assert currents.read_text() == "an earlier run"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["current.h5", "deposit.h5"]


def _left_as(target, existing):
    """The target as a failed write must leave it: the earlier bytes, or none."""
    return target.read_bytes() == b"an earlier run" if existing else not target.exists()


@pytest.mark.parametrize("cap, written", [(2, False), (4, True), (0, True)])
def test_the_widths_of_a_laser_deposit_file_share_one_gain_cluster_cap(tmp_path, cap, written) -> None:
    # each deposit grows 2 gain clusters alone, at either width: the event
    # makes 4, whether its deposits are one width or two
    narrow = 400e-12 / math.sqrt(2)
    deposits = tmp_path / "deposit.h5"
    write_deposits(
        str(deposits),
        Deposits(1, {}, "any", None, [EventDeposits(
            0, ["Device"] * 2, [50.0] * 2, [50.0] * 2, [23.5, 13.3], [0.0] * 2, [0.0] * 2,
            pairs=[70.0, 12.0], t_fwhm=[400e-12, narrow],
        )]),
    )
    device = _local_gain_device(gain_pair_threshold=1e30, gain_max_carriers=cap)
    currents = tmp_path / "current.h5"
    currents.write_bytes(b"an earlier run")

    if written:
        write_laser_deposit_currents(str(deposits), str(currents), device, _LocalGainField())
        assert [event.event for event in read_sparse_currents(str(currents)).events] == [0]
    else:
        with pytest.raises(ValueError, match="gain_max_carriers = 2"):
            write_laser_deposit_currents(str(deposits), str(currents), device, _LocalGainField())
        assert _left_as(currents, True)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["current.h5", "deposit.h5"]


@pytest.mark.parametrize(
    "column, values, reason",
    [
        ("event", [0.5], "one event, 0"),
        ("event", [0.0], "one event, 0"),
        ("event", [False], "one event, 0"),
        ("count", [2], "values of detector of shape"),
        ("count", [1.0], "one count of them"),
        ("t_fwhm", [1e-10, 2e-10], "values of t_fwhm of shape"),
        ("detector", [], "values of detector of shape"),
        ("x", [[50.0]], "values of x of shape"),
        ("e", [np.nan], "e must be finite numbers"),
        ("x", [np.nan], "x must be finite numbers"),
        ("y", [np.inf], "y must be finite numbers"),
        ("z", [np.nan], "z must be finite numbers"),
        ("t", [np.nan], "t must be finite numbers"),
        ("pairs", [np.inf], "pairs must be finite numbers"),
        ("pairs", [-1.0], "pairs must not be negative"),
        ("t_fwhm", [True], "t_fwhm must be finite numbers"),
        ("t_fwhm", [-1e-10], "t_fwhm must be positive"),
    ],
)
@pytest.mark.parametrize("existing", [True, False])
def test_a_laser_deposit_file_is_checked_as_stored(tmp_path, column, values, reason, existing) -> None:
    deposits = tmp_path / "deposit.h5"
    _laser_deposits(deposits, [1e-10], [1.0])
    with h5py.File(deposits, "r+") as file:
        del file[column]
        if column == "detector":
            file.create_dataset(column, (0,), dtype=h5py.string_dtype())
        else:
            file[column] = values
    currents = tmp_path / "current.h5"
    if existing:
        currents.write_bytes(b"an earlier run")
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})

    with pytest.raises(ValueError, match=reason) as error:
        write_laser_deposit_currents(str(deposits), str(currents), device, _UniformField())

    assert str(deposits) in str(error.value)
    assert _left_as(currents, existing)


def _spoil(file, case):
    if case == "numeric detector":
        del file["detector"]
        file["detector"] = [123]
    elif case == "detector not UTF-8":
        file["detector"][0] = b"\xff"
    elif case.startswith("no "):
        del file.attrs[case.removeprefix("no ")]
    else:
        del file["x"]
        if case == "x a group":
            file.create_group("x")
        else:
            file["x"] = h5py.SoftLink("/nothing")


@pytest.mark.parametrize(
    "case, reason",
    [
        ("numeric detector", "string datatype"),
        ("detector not UTF-8", "utf-8"),
        ("no generated_events", "generated_events"),
        ("no require", "require"),
        ("x a group", "x is not a dataset"),
        ("x a broken link", "values of x"),
    ],
)
@pytest.mark.parametrize("existing", [True, False])
def test_a_laser_deposit_file_unreadable_as_deposits_is_refused_before_drifting(
    tmp_path, case, reason, existing
) -> None:
    deposits = tmp_path / "deposit.h5"
    _laser_deposits(deposits, [1e-10], [1.0])
    with h5py.File(deposits, "r+") as file:
        _spoil(file, case)
    currents = tmp_path / "current.h5"
    if existing:
        currents.write_bytes(b"an earlier run")
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})

    with patch.object(cal_current, "CalCurrentLaser") as drift, pytest.raises(ValueError, match=reason) as error:
        write_laser_deposit_currents(str(deposits), str(currents), device, _UniformField())

    assert str(deposits) in str(error.value)
    drift.assert_not_called()
    assert _left_as(currents, existing)


def test_a_file_an_interrupted_write_left_beside_the_currents_is_not_added_to(tmp_path) -> None:
    _laser_deposits(tmp_path / "deposit.h5", [1e-10], [10.0])
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})
    for name in ("current.h5.partial", "current.h5"):
        write_laser_deposit_currents(str(tmp_path / "deposit.h5"), str(tmp_path / name), device, _UniformField())

    assert [event.event for event in read_sparse_currents(str(tmp_path / "current.h5")).events] == [0]


@pytest.mark.parametrize("existing", [True, False])
def test_currents_that_cannot_be_drawn_are_not_written(tmp_path, existing) -> None:
    _laser_deposits(tmp_path / "deposit.h5", [1e-10], [10.0])
    (tmp_path / "plots").write_text("a file where the pictures should go")
    currents = tmp_path / "current.h5"
    if existing:
        currents.write_bytes(b"an earlier run")
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})

    with pytest.raises(OSError):
        write_laser_deposit_currents(
            str(tmp_path / "deposit.h5"), str(currents), device, _UniformField(), str(tmp_path / "plots")
        )

    assert _left_as(currents, existing)
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(
        ["deposit.h5", "plots", *(["current.h5"] if existing else [])]
    )
