from types import SimpleNamespace

import numpy as np
import pytest
import ROOT

from raser.core.analysis import waveform_stats
from raser.core.analysis.waveform_stats import LANDAU_PEAK
from raser.core.analysis.waveform_stats import WaveformStatistics
from raser.core.analysis.waveform_stats import bin_edges
from raser.core.analysis.waveform_stats import cell_offset
from raser.core.analysis.waveform_stats import fit_data_landau
from raser.core.reconstruction.event import InputWaveform

# a triangle: 2 per bin up to 10 in bin 6, then down again
TRIANGLE = np.array([0.0, 0, 2, 4, 6, 8, 10, 8, 6, 4, 2, 0, 0])


# Deliberate change: `np.nextafter(high, np.inf)` in bin_edges back to `high`
# (the largest value is then on the upper edge, outside the last bin), or the
# `float(...)` of the ends dropped (float32 ends give float32 edges).
def test_bin_edges_are_float64_and_hold_both_ends_of_the_range() -> None:
    low, high = np.float32(0.1), np.float32(0.7)

    edges = bin_edges(low, high, 3)

    assert edges.dtype == np.float64
    assert edges[0] == float(low)
    assert edges[-1] == np.nextafter(float(high), np.inf)
    assert np.diff(edges) == pytest.approx(
        np.full(3, (float(high) - float(low)) / 3), rel=1e-12, abs=0
    )


# Deliberate change: the widening of a range without width in bin_edges
# dropped (the edges are then all the same value).
@pytest.mark.parametrize("value", [3.25, 0])
def test_bin_edges_of_one_value_are_one_unit_wide_about_it(value) -> None:
    edges = bin_edges(value, value, 4)

    assert edges == pytest.approx(value + np.array([-0.5, -0.25, 0.0, 0.25, 0.5]), rel=1e-12, abs=1e-15)
    assert np.all(np.diff(edges) > 0)


# Deliberate change: `min(low, top - least)` in bin_edges back to `low` (100
# bins between two neighbouring float64 values have three different edges),
# or `np.finfo(float).tiny` dropped from `least` (the last range fails: a
# hundredth of it, 6.53 float64 steps, is no float64).
@pytest.mark.parametrize(
    "low, high",
    [
        (1.0e-9, np.nextafter(1.0e-9, np.inf)),
        (1.0e20, 1.0e20),  # half a unit is less than a float64 step there
        (-1.0, np.nextafter(-1.0, 0.0)),  # the float64 step doubles below -1
        (0.0, 5.0e-324),
        (-3.6106751964916e-310, -3.61067519645936e-310),  # 653 float64 steps wide
    ],
)
def test_bin_edges_of_a_range_of_a_few_float64_steps_rise_strictly(low, high) -> None:
    edges = bin_edges(low, high, 100)

    assert edges.dtype == np.float64 and len(edges) == 101
    assert np.all(np.diff(edges) > 0)
    assert edges[0] <= low
    assert edges[-2] <= high < edges[-1]  # the largest value is in the last bin


# Deliberate change: the check of the range in bin_edges dropped (edges are
# returned for all of these), `low <= high` dropped from it (edges for 1 to
# 0), or `np.isfinite(top - low)` dropped from it (edges for the last three).
@pytest.mark.parametrize(
    "low, high",
    [(1.0, 0.0), (1.0, np.nan), (np.nan, 1.0), (0.0, np.inf), (-np.inf, 0.0), (np.inf, np.inf)],
)
def test_bin_edges_of_a_range_that_is_reversed_or_not_finite_are_refused(low, high) -> None:
    with pytest.raises(ValueError, match="histogram range"):
        bin_edges(low, high, 100)


# Deliberate change: the fold of 0.5 in cell_offset dropped (x - round(x) is
# +0.5 at 0.5 and 2.5 but -0.5 at 1.5), or `round(position)` changed to
# `math.floor(position + 0.5)` (0.49999999999999994 gives -0.5000000000000001).
@pytest.mark.parametrize(
    "position, offset",
    [
        (0.25, 0.25),
        (3.75, -0.25),
        (-1.25, -0.25),
        (7.0, 0.0),
        (0.5, -0.5),
        (1.5, -0.5),
        (2.5, -0.5),
        (-0.5, -0.5),
        (0.49999999999999994, 0.49999999999999994),
    ],
)
def test_cell_offset_is_from_the_nearest_electrode_in_half_open_cell(position, offset) -> None:
    assert cell_offset(position) == offset


# Deliberate change: `+LANDAU_PEAK*sigma` in fit_data_landau dropped (the
# location parameter, 30, is reported in place of the peak).
@pytest.mark.root
def test_landau_fit_reports_where_the_density_peaks() -> None:
    # the expected counts of a Landau density of location 30 and width 4
    histo = ROOT.TH1F("", "", 100, bin_edges(20.0, 50.0, 100))
    for k in range(1, 101):
        histo.SetBinContent(k, 1.0e4 * ROOT.TMath.Landau(histo.GetBinCenter(k), 30.0, 4.0))

    function, mean, _, sigma, _ = fit_data_landau(histo, 20.0, 50.0)

    assert sigma == pytest.approx(4.0, rel=1e-3, abs=0)
    assert mean == pytest.approx(30.0 + LANDAU_PEAK * 4.0, rel=1e-4, abs=0)
    # the reported value is where the fitted curve is highest
    assert mean == pytest.approx(function.GetMaximumX(20.0, 50.0), rel=1e-6, abs=0)


def _statistics(tmp_path, monkeypatch, kind):
    """Statistics of a three-strip device of 50 um pitch writing to
    `tmp_path`, and the list that takes the histograms of `kind` it makes."""
    made = []
    original = getattr(ROOT, kind)

    def recorded(*arguments):
        made.append(original(*arguments))
        return made[-1]

    monkeypatch.setattr(waveform_stats.ROOT, kind, recorded)
    device = SimpleNamespace(det_model="strip", read_ele_num=3, p_x=50.0, l_y=1000.0)
    statistics = WaveformStatistics(device, 3.0, 5.0)
    statistics.output_path = str(tmp_path)
    return statistics, made


# Deliberate change: the y edges of the TH2F in ita_calibration back to the
# range 0.5 ... -0.5 (ROOT then chooses the range from the values), or
# `cell_offset` there back to `x - round(x)` (0.5 - round(0.5) is +0.5, out of
# the range).
@pytest.mark.root
def test_eta_calibration_fills_both_offsets_into_the_same_cells(tmp_path, monkeypatch) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH2F")
    # in pitches: (0.225, 1.325), (2.875, 2.775), and halfway (1.5, 0.5)
    original_x = [11.25, 143.75, 75.0]
    reconstructed = [1.325, 2.775, 0.5]

    statistics.ita_calibration(reconstructed, original_x, 50.0, "ita", "tag")

    (histo,) = made
    for axis in (histo.GetXaxis(), histo.GetYaxis()):
        assert (axis.GetNbins(), axis.GetXmin(), axis.GetXmax()) == (20, -0.5, 0.5)
    # cells of 0.05: 0.225 is in cell 15 and 0.325 in 17, -0.125 in 8 and
    # -0.225 in 6, and halfway between two strips is the first cell of both
    assert histo.GetBinContent(15, 17) == 1
    assert histo.GetBinContent(8, 6) == 1
    assert histo.GetBinContent(1, 1) == 1
    assert histo.Integral() == 3


# Deliberate change: `bin_edges(...)` in gravity_center_fill back to the
# range `x2_min, x2_max` (the largest value is in the overflow, and ROOT
# chooses the range of values that are all the same).
@pytest.mark.root
@pytest.mark.parametrize(
    "values, low, high",
    [([0.0, 1.0, 2.5, 4.0], 0.0, 4.0), ([0, 0, 0], -0.5, 0.5)],
)
def test_histogram_over_the_extent_of_the_values_holds_all_of_them(
    tmp_path, monkeypatch, values, low, high
) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")

    statistics.gravity_center_fill(values, "gravity_center", "tag")

    (histo,) = made
    axis = histo.GetXaxis()
    assert axis.GetXbins().GetSize() == 401  # the edges are given one by one
    assert (axis.GetXmin(), axis.GetXmax()) == (low, np.nextafter(high, np.inf))
    assert histo.Integral() == len(values)
    assert histo.GetBinContent(histo.FindBin(max(values))) >= 1
    assert (histo.GetBinContent(0), histo.GetBinContent(401)) == (0, 0)


# Deliberate change: `min(low, top - least)` in bin_edges back to `low` (ROOT
# reports that bin edges must be in increasing order, and the larger value is
# in bin 101 of 400), or `4 * bins` there changed to `bins` (a bin is one
# float64 step and the two values are in the last two bins).
@pytest.mark.root
def test_histogram_of_two_neighbouring_float64_values_holds_both_in_its_last_bin(
    tmp_path, monkeypatch
) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")
    values = [1.0e-9, float(np.nextafter(1.0e-9, np.inf))]

    statistics.gravity_center_fill(values, "gravity_center", "tag")

    (histo,) = made
    axis = histo.GetXaxis()
    edges = np.array([axis.GetBinLowEdge(k) for k in range(1, 402)])
    assert axis.GetXbins().GetSize() == 401 and np.all(np.diff(edges) > 0)
    assert histo.GetBinContent(400) == len(values)
    assert histo.Integral() == len(values)
    assert (histo.GetBinContent(0), histo.GetBinContent(401)) == (0, 0)


# Deliberate change: the loop over the keys that start with "CFD" in draw
# back to the fixed key "CFD50" (KeyError for a fraction of 0.3).
@pytest.mark.root
def test_draw_fits_the_constant_fraction_time_under_the_key_of_its_fraction(tmp_path) -> None:
    device = SimpleNamespace(det_model="planar", l_x=1300.0, l_y=1300.0)
    statistics = WaveformStatistics(device, 3.0, 5.0)
    for k in range(30):
        event = InputWaveform([TRIANGLE * (1 + k / 30)], k * 1.0e-11, 1.0e-9, 0.0, 3.0, 5.0, 1300.0, 1300.0, CFD=0.3)
        statistics.fill_data(event.data)

    statistics.draw(tmp_path, "tag")

    assert (tmp_path / "tag_CFD30.pdf").is_file()
    assert not (tmp_path / "tag_CFD50.pdf").exists()
    # one electrode: every centre of gravity is 0, drawn one unit wide about it
    assert (tmp_path / "tag_gravity_center_amplitude.pdf").is_file()
