import re
import warnings

import numpy as np
import pytest

from raser.core.reconstruction.event import InputWaveform
from raser.core.reconstruction.event import cfd_labels
from raser.core.reconstruction.event import get_amplitude
from raser.core.reconstruction.event import get_CFD50
from raser.core.reconstruction.event import get_charge
from raser.core.reconstruction.event import get_CoG
from raser.core.reconstruction.event import get_ToA
from raser.core.reconstruction.event import get_ToT
from raser.core.reconstruction.event import net_pulse
from raser.core.reconstruction import event_table as event_table_module
from raser.core.reconstruction.event_table import ELECTRODE_COLUMNS
from raser.core.reconstruction.event_table import EVENT_COLUMNS
from raser.core.reconstruction.event_table import chosen_edges
from raser.core.reconstruction.event_table import cluster
from raser.core.reconstruction.event_table import cluster_members
from raser.core.reconstruction.event_table import constant_fractions
from raser.core.reconstruction.event_table import empty_signal_event_table
from raser.core.reconstruction.event_table import event_table
from raser.core.reconstruction.event_table import read_event_table
from raser.core.reconstruction.event_table import write_event_table
from raser.core.readout.waveforms import EventWaveforms, Waveforms

# a triangle: 2 per bin up to 10 in bin 6, then down again
TRIANGLE = np.array([0.0, 0, 2, 4, 6, 8, 10, 8, 6, 4, 2, 0, 0])
# rises as the triangle, then stays at 10 to the end
STEP = np.array([0.0, 0, 2, 4, 6, 8, 10, 10, 10, 10, 10, 10, 10])
T0, DT = 3.0e-9, 1.0e-9  # bin i is centred at (3.5 + i) ns


def test_quantities_of_a_triangle() -> None:
    times = T0 + (np.arange(len(TRIANGLE)) + 0.5) * DT

    amplitude, peak = get_amplitude(TRIANGLE)
    assert (amplitude, peak) == (10.0, 6)
    # 3 lies midway between bin 2 (2) and bin 3 (4), and again between bin 9 and bin 10
    assert get_ToA(times, TRIANGLE, 3.0, peak) == pytest.approx(6.0e-9)
    assert get_ToT(times, TRIANGLE, 3.0, peak) == pytest.approx(7.0e-9)
    # half the peak, 5, lies midway between bin 3 (4) and bin 4 (6)
    assert get_CFD50(times, TRIANGLE, 0.5, peak) == pytest.approx(7.0e-9)
    assert get_charge(TRIANGLE) == 50.0


def test_threshold_near_the_peak_is_crossed_by_the_bins_next_to_it() -> None:
    # a sharp pulse: the edges are steep next to the peak and slow after,
    # so a line through bins farther from the peak lands elsewhere
    samples = np.array([0.0, 1, 2, 7, 10, 4, 3, 2, 1, 0])
    times = (np.arange(len(samples)) + 0.5) * 1.0e-9
    _, peak = get_amplitude(samples)

    # 9 is a third of the way from 10 back to 7 (bins 4 and 3), and a sixth
    # of the way from 10 down to 4 (bins 4 and 5)
    assert get_ToA(times, samples, 9.0, peak) == pytest.approx((4.5 - 1 / 3) * 1.0e-9)
    assert get_ToT(times, samples, 9.0, peak) == pytest.approx((1 / 3 + 1 / 6) * 1.0e-9)


# deliberate change: either `return 0.0` restored.
def test_a_pulse_without_a_falling_or_a_rising_crossing_has_no_ToT() -> None:
    samples = np.array([0.0, 1, 2, 7, 10, 10, 10, 10])
    times = (np.arange(len(samples)) + 0.5) * 1.0e-9
    _, peak = get_amplitude(samples)

    # it never falls below 3 again
    assert get_ToT(times, samples, 3.0, peak) is None

    # bin 0 is already above 3: no ToA
    samples = np.array([5.0, 7, 10, 4, 1])
    _, peak = get_amplitude(samples)
    assert get_ToT(times, samples, 3.0, peak) is None


def test_one_electrode_event_takes_its_bins_from_t0_and_dt() -> None:
    event = InputWaveform([TRIANGLE], T0, DT, 0.0, 3.0, 5.0, 1300.0, 1300.0)

    assert event.data["amplitude"] == 10.0
    assert event.data["ToA"] == pytest.approx(6.0e-9)
    assert event.data["CFD50"] == pytest.approx(7.0e-9)


# Deliberate change: `cfd_label(self.CFD)` in InputWaveform.get_total_data
# back to the fixed key "CFD50".
def test_constant_fraction_time_is_stored_under_the_key_of_its_fraction() -> None:
    event = InputWaveform([TRIANGLE], T0, DT, 0.0, 3.0, 5.0, 1300.0, 1300.0, CFD=0.3)

    # 30 % of the peak, 3, lies midway between bin 2 (2) and bin 3 (4)
    assert event.data["CFD30"] == pytest.approx(6.0e-9, rel=1e-12, abs=0)
    assert "CFD50" not in event.data


# Deliberate change: `:g` in cfd_label back to `round(...)` (0.125 becomes
# CFD12 and 0.201, 0.204 both CFD20).
def test_constant_fraction_keys_name_the_percentage() -> None:
    assert cfd_labels([0.1, 0.125, 0.29, 0.5, 0.7]) == ["CFD10", "CFD12.5", "CFD29", "CFD50", "CFD70"]
    assert cfd_labels([0.201, 0.204]) == ["CFD20.1", "CFD20.4"]


# Deliberate change: the `cfd_labels(fractions)` line in event_table dropped,
# or the comparison of the number of keys in cfd_labels dropped; for the
# float32 fractions, `float(fraction)` in cfd_label dropped (their percentages
# are 20.0002 and 20.0003 in float32, and the table is made; the table keeps
# them as float64, both 20.0003, and its times cannot be read).
@pytest.mark.parametrize(
    "fractions, key",
    [
        ((0.2, 0.5, 0.2), "CFD20"),
        ((0.2, 0.2000001), "CFD20"),
        ((np.float32(0.2000025), np.float32(0.20000252)), "CFD20.0003"),
    ],
)
def test_fractions_of_one_key_are_refused(fractions, key) -> None:
    waveforms = Waveforms(
        ["a"], 1.0e-9, [EventWaveforms(0, 0.0, np.array([np.concatenate([np.zeros(50), TRIANGLE])]), ["a"])], ["rising"], 50.0e-9
    )

    with pytest.raises(ValueError, match=f"two of them have the same key among .*'{key}'"):
        event_table(waveforms, 0.5, 0.5, fractions, ["rising"])


def test_event_below_the_amplitude_threshold_has_no_time() -> None:
    event = InputWaveform([TRIANGLE], T0, DT, 0.0, 3.0, 11.0, 1300.0, 1300.0)

    assert event.data["amplitude"] is None
    assert event.data["CFD50"] is None


def test_cluster_of_three_strips_weighs_the_strips_by_amplitude() -> None:
    # strips 1 and 2 carry 10 and 5; strip 0 stays below the threshold
    voltage = [0.1 * TRIANGLE, TRIANGLE, 0.5 * TRIANGLE]
    event = InputWaveform(voltage, T0, DT, 80.0, 3.0, 4.0, 80.0, 1300.0)

    assert event.data["cluster_size_amplitude"] == 2
    assert event.data["gravity_center_amplitude"] == pytest.approx((1 * 10 + 2 * 5) / 15)
    # the track is at 80 / 80 = 1 strip
    assert event.data["gravity_center_amplitude_error"] == pytest.approx(1 / 3)


# deliberate change: None written as 0 in InputWaveform.
def test_one_strip_whose_pulse_does_not_fall_has_no_ToT() -> None:
    event = InputWaveform([STEP], T0, DT, 0.0, 3.0, 5.0, 1300.0, 1300.0)

    assert event.data["ToT"] is None
    assert event.data["amplitude"] == 10.0


# deliberate change: the check dropped, so that the ToT of the strips that
# have one is summed.
def test_a_cluster_with_a_strip_without_ToT_has_no_ToT_quantities() -> None:
    voltage = [0.1 * TRIANGLE, TRIANGLE, STEP]
    event = InputWaveform(voltage, T0, DT, 80.0, 3.0, 4.0, 80.0, 1300.0)

    assert event.data["ToT"] is None
    assert event.data["gravity_center_ToT"] is None
    assert event.data["cluster_size_ToT"] == 0
    assert event.data["gravity_center_ToT_error"] is None
    # the amplitude cluster is unchanged: strips 1 and 2 carry 10 each
    assert event.data["cluster_size_amplitude"] == 2
    assert event.data["gravity_center_amplitude"] == pytest.approx((1 * 10 + 2 * 10) / 20)


def test_centre_of_gravity_weighs_the_bins_above_the_threshold() -> None:
    # 1 is below the threshold 3: only 4, 10, 6, 4 at 1.5, 2.5, 3.5, 4.5 ns count
    samples = np.array([1.0, 4, 10, 6, 4, 1, 8])
    times = (np.arange(len(samples)) + 0.5) * 1.0e-9

    center = get_CoG(times, samples, 3.0, 2)

    assert center == pytest.approx((1.5 * 4 + 2.5 * 10 + 3.5 * 6 + 4.5 * 4) / 24 * 1.0e-9)


def test_samples_below_the_baseline_do_not_count_as_pulse() -> None:
    # a dip to -12 right before the edge is farther from zero than the peak
    samples = np.array([0.0, -12, 4, 6, 8, 10, 8, 6, 4, 2, 0])
    times = (np.arange(len(samples)) + 0.5) * 1.0e-9

    amplitude, peak = get_amplitude(samples)

    assert (amplitude, peak) == (10.0, 5)
    # the dip is below the threshold 3: the edge crosses it 15 / 16 of the
    # way from the dip to the 4 after it, and falls through it midway from 4 to 2
    assert get_ToA(times, samples, 3.0, peak) == pytest.approx((1.5 + 15 / 16) * 1.0e-9)
    assert get_ToT(times, samples, 3.0, peak) == pytest.approx((9.0 - 1.5 - 15 / 16) * 1.0e-9)


def test_net_pulse_is_the_samples_about_the_mean_of_the_first_ones() -> None:
    # 200 samples at 5 +- 1 before a pulse that reaches 20 below them
    before = 5.0 + np.tile([1.0, -1.0], 100)
    samples = np.concatenate([before, [5.0, -5.0, -15.0, -5.0, 5.0]])

    net, baseline, noise = net_pulse(samples, 200)

    assert (baseline, noise) == pytest.approx((5.0, 1.0))
    assert net[200:] == pytest.approx(np.array([0.0, -10.0, -20.0, -10.0, 0.0]))


def test_waveform_without_samples_after_the_baseline_is_an_error() -> None:
    with pytest.raises(ValueError, match="200 samples, not more than the 200"):
        net_pulse(np.zeros(200), 200)


@pytest.mark.parametrize("bad, at", [(np.nan, 10), (np.inf, 10), (-np.inf, 205)])
def test_a_trace_with_a_sample_that_is_not_finite_is_an_error(bad, at) -> None:
    # a NaN in the baseline would make every net sample NaN, read as no pulse
    samples = np.concatenate([np.zeros(200), 1000.0 * TRIANGLE])
    samples[at] = bad

    with pytest.raises(ValueError, match=f"sample {at} of 213 is {bad}"):
        net_pulse(samples, 200)


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_a_last_sample_that_is_not_finite_is_an_error(bad) -> None:
    samples = np.concatenate([np.zeros(200), 1000.0 * TRIANGLE])
    samples[-1] = bad

    with pytest.raises(ValueError, match=f"sample 212 of 213 is {bad}"):
        net_pulse(samples, 200)


def test_samples_are_checked_before_the_baseline_is_averaged() -> None:
    # +inf and -inf in the baseline: their mean is an invalid operation,
    # which raises here unless the samples are refused first
    samples = np.concatenate([np.zeros(200), 1000.0 * TRIANGLE])
    samples[[3, 4]] = [np.inf, -np.inf]

    with np.errstate(invalid="raise"):
        with pytest.raises(ValueError, match="sample 3 of 213 is inf"):
            net_pulse(samples, 200)


def test_a_complex_trace_is_an_error_before_its_imaginary_part_is_dropped() -> None:
    samples = np.array(
        [complex(0.25, np.nan), 0.25, 0.25, 0.260, 0.25], dtype=np.complex128
    )

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match="complex128, not real voltages"):
            net_pulse(samples, 2)


def _direct_table(samples):
    waveforms = Waveforms(
        ["top"], 1e-9, [EventWaveforms(0, 0.0, samples[None, :], ["top"])],
        ["rising"], 2e-9,
    )
    return event_table(waveforms, 0.005, 0.005, (0.5,), ["rising"])


@pytest.mark.parametrize(
    "first",
    [
        np.complex128(complex(0.25, np.nan)),
        np.complex64(complex(0.25, np.nan)),
        complex(0.25, np.nan),
        complex(0.25, 0.0),
    ],
)
def test_a_complex_item_of_an_object_trace_is_an_error(first) -> None:
    # the 10 mV pulse is selected once the imaginary part of the first
    # sample is dropped; the item has to be refused before that
    samples = np.array([first, 0.25, 0.25, 0.260, 0.25], dtype=object)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match="object, not real voltages"):
            net_pulse(samples, 2)
        with pytest.raises(ValueError, match="object, not real voltages"):
            _direct_table(samples)


@pytest.mark.parametrize("peak, hit", [(0.254, False), (0.260, True)])
def test_a_real_object_trace_is_read_as_its_voltages(peak, hit) -> None:
    samples = np.array([0.25, 0.25, 0.25, peak, 0.25], dtype=object)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        table = _direct_table(samples)

    assert table.columns["above"][0, 0] == hit
    assert table.columns["selected"][0] == hit
    assert np.isnan(table.columns["ToA"][0, 0]) != hit
    assert np.isnan(table.columns["CFD"][0, 0, 0]) != hit


def _table(samples, dt, pre_window):
    waveforms = Waveforms(
        ["a"],
        dt,
        [EventWaveforms(0, 0.0, np.array([samples]), ["a"])],
        ["rising"],
        pre_window,
    )
    return event_table(waveforms, 0.5, 0.5, (0.5,), ["rising"])


def test_baseline_is_taken_from_the_part_before_the_pulse_only() -> None:
    # 50 bins of 1 ns at 0.25, then a pulse a thousand times larger
    samples = np.concatenate([np.full(50, 0.25), 1000.0 * TRIANGLE])

    table = _table(samples, 1.0e-9, 50.0e-9)

    assert table.columns["baseline"][0, 0] == 0.25
    assert table.columns["noise"][0, 0] == 0.0


def test_a_direct_trace_with_a_nan_in_its_baseline_is_not_a_missed_event() -> None:
    samples = np.concatenate([np.full(50, 0.25), 1000.0 * TRIANGLE])
    assert _table(samples, 1.0e-9, 50.0e-9).columns["above"][0, 0]
    samples[3] = np.nan

    with pytest.raises(ValueError, match="sample 3 of"):
        _table(samples, 1.0e-9, 50.0e-9)


def test_the_times_of_a_finite_pulse_below_threshold_stay_nan() -> None:
    samples = np.concatenate([np.full(50, 0.25), 0.04 * TRIANGLE])

    table = _table(samples, 1.0e-9, 50.0e-9)

    assert not table.columns["above"][0, 0]
    assert np.isnan(table.columns["ToA"][0, 0])
    assert np.isnan(table.columns["CFD"][0, 0, 0])


@pytest.mark.parametrize(
    "pre_window, bins", [(15.0e-9, 240), (240 * 62.5e-12 - 31.25e-12, 239)]
)
def test_baseline_holds_the_whole_bins_of_the_part_before_the_pulse(
    monkeypatch, pre_window, bins
) -> None:
    taken = []

    def counted(samples, baseline_points):
        taken.append(baseline_points)
        return net_pulse(samples, baseline_points)

    monkeypatch.setattr(event_table_module, "net_pulse", counted)

    _table(np.zeros(300), 62.5e-12, pre_window)

    # 15 ns is exactly 240 bins of 62.5 ps; half a bin less is 239 whole ones
    assert taken == [bins]


def test_part_before_the_pulse_of_one_bin_is_an_error() -> None:
    with pytest.raises(ValueError) as error:
        _table(np.zeros(20), 1.0e-9, 1.5e-9)

    assert str(error.value) == (
        "the baseline before the pulse holds 1 samples of 1e-09 s in "
        "pre_window 1.5e-09 s: lengthen readout.pre_window_ns"
    )


def test_equal_cluster_amplitudes_take_the_lowest_electrode_index(tmp_path) -> None:
    electrodes = ["left", "middle", "right"]
    edges = ["rising"] * 3
    # The traces are saved in the reverse of the electrode ordering.
    record = EventWaveforms(
        12, T0, np.array([TRIANGLE, TRIANGLE, 0.3 * TRIANGLE]), electrodes[::-1]
    )
    table = event_table(
        Waveforms(electrodes, DT, [record], edges, 2 * DT), 3, 10, (0.5,), edges
    )
    path = tmp_path / "reconstruction.h5"
    write_event_table(path, table)
    rows = read_event_table(path).columns

    assert rows["selected"].tolist() == [True]
    assert rows["cluster_size"].tolist() == [3]
    assert rows["cluster_center"][0] == pytest.approx(30 / 23)
    assert rows["cluster_seed"].dtype == np.int64
    assert rows["cluster_seed"].tolist() == [1]


def test_zero_waveform_at_zero_threshold_has_no_time_or_cluster() -> None:
    electrodes = ["flat", "pulse"]
    edges = ["rising", "rising"]
    zero = np.zeros_like(TRIANGLE)
    waveforms = Waveforms(
        electrodes,
        DT,
        [
            EventWaveforms(2, T0, np.array([zero, zero]), electrodes),
            EventWaveforms(3, T0, np.array([zero, TRIANGLE]), electrodes),
        ],
        edges,
        2 * DT,
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        table = event_table(waveforms, 0.0, 0.0, (0.5,), edges)
    rows = table.columns

    assert rows["traced"].all()
    assert rows["amplitude"][0].tolist() == [0.0, 0.0]
    assert rows["above"].tolist() == [[False, False], [False, True]]
    assert rows["selected"].tolist() == [False, True]
    assert rows["cluster_size"].tolist() == [0, 1]
    assert rows["cluster_seed"].tolist() == [-1, 1]
    assert np.isnan(rows["CoG"][0]).all()
    assert np.isnan(rows["CoG"][1, 0])
    assert rows["CoG"][1, 1] == pytest.approx(T0 + 6.5 * DT)


def test_empty_signal_table_round_trips_with_waveform_metadata(tmp_path) -> None:
    table = empty_signal_event_table(
        threshold=0.003,
        amplitude_threshold=0.005,
        fractions=(np.float32(0.5), np.float64(0.75)),
        electrodes=["left", "right"],
        edges=["rising", "falling"],
    )
    path = tmp_path / "empty.h5"
    write_event_table(path, table)
    result = read_event_table(path)

    assert len(result) == 0
    assert result.hits == "signal"
    assert (result.threshold, result.amplitude_threshold) == (0.003, 0.005)
    assert result.fractions == (0.5, 0.75)
    assert result.electrodes == ["left", "right"]
    assert result.edges == ["rising", "falling"]
    assert set(result.columns) == {*EVENT_COLUMNS, *ELECTRODE_COLUMNS, "CFD"}
    assert all(result.columns[name].shape == (0,) for name in EVENT_COLUMNS)
    assert all(result.columns[name].shape == (0, 2) for name in ELECTRODE_COLUMNS)
    assert result.columns["cluster_seed"].dtype == np.int64
    assert result.columns["CFD"].shape == (0, 2, 2)


@pytest.mark.parametrize(
    ("names", "starts", "message"),
    [
        (["a", "b"], np.array([T0]), "1 t0 values for 2 waveforms"),
        (["a", "b"], np.array([T0, np.nan]), "finite real"),
        (["a", "b"], np.inf, "finite real"),
        (["a", "a"], T0, "known and distinct"),
        (["a", "c"], T0, "known and distinct"),
    ],
)
def test_event_table_rejects_invalid_waveform_rows(names, starts, message):
    edges = ["rising", "rising"]
    record = EventWaveforms(29, starts, np.tile(TRIANGLE, (2, 1)), names)
    waveforms = Waveforms(["a", "b"], DT, [record], edges, 2 * DT)

    with pytest.raises(ValueError, match=rf"digitizer\.h5: event 29.*{message}"):
        event_table(waveforms, 1, 1, (0.5,), edges, source="digitizer.h5")


def test_numpy_real_fractions_keep_their_order_and_column_names() -> None:
    values, names = constant_fractions((np.float32(0.5), np.float64(0.25)))

    assert values == (0.5, 0.25)
    assert names == ("CFD50", "CFD25")
    assert all(type(value) is float for value in values)


@pytest.mark.parametrize(
    "fractions",
    [
        (True,),
        (np.bool_(True),),
        (0.0,),
        (1.0,),
        (float("nan"),),
        (float("inf"),),
        ("0.5",),
        (0.5, 0.5),
        (0.5, 0.5000001),
    ],
)
def test_invalid_or_colliding_fractions_are_rejected(fractions) -> None:
    with pytest.raises(ValueError, match="fraction"):
        constant_fractions(fractions)


@pytest.mark.parametrize(
    ("amplitudes", "threshold", "amplitude_threshold", "expected_members", "expected_seed"),
    [
        ([4.0, 4.0, 10.0, 4.0, 4.0], 3.0, 5.0, [1, 2, 3], 2),
        ([10.0, 0.0, 10.0], 3.0, 5.0, [0, 2], 0),
        ([2.0, 4.0, 4.0], 3.0, 5.0, [], -1),
    ],
)
def test_cluster_members_matches_cluster_membership_and_seed(
    amplitudes, threshold, amplitude_threshold, expected_members, expected_seed
) -> None:
    members = cluster_members(amplitudes, threshold, amplitude_threshold)
    size, center, seed = cluster(amplitudes, threshold, amplitude_threshold)

    assert members == expected_members
    assert size == len(members)
    assert seed == expected_seed
    if members:
        weights = np.array([amplitudes[j] for j in members], dtype="float64")
        assert center == pytest.approx(float(np.dot(members, weights) / weights.sum()))
    else:
        assert np.isnan(center)


@pytest.mark.parametrize("given", [["rising"], {"rising": 1}, ("rising",)])
def test_chosen_edges_refuses_a_non_string_edge_with_the_value(given) -> None:
    with pytest.raises(ValueError, match=re.escape(repr(given))):
        chosen_edges(given, ["rising"], ["top"])


def test_chosen_edges_takes_the_given_string_for_every_electrode() -> None:
    edges, notes = chosen_edges("rising", ["rising", "falling"], ["a", "b"])
    assert edges == ["rising", "rising"]
    assert len(notes) == 1 and "b" in notes[0]
