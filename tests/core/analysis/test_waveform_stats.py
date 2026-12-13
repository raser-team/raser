import os
import subprocess
import sys
from pathlib import Path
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


# Deliberate change: `origin_x` dropped from the true offset (the event of
# 32 um then sits at 1.6 pitches instead of 0.125), or its default changed
# from 0.0 (the truth is no longer measured from the first strip).
@pytest.mark.root
def test_eta_calibration_measures_the_true_offset_from_the_first_strip(tmp_path, monkeypatch) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH2F")

    statistics.ita_calibration([1.125], [32.5], 20.0, "ita", "tag", origin_x=30.0)

    (histo,) = made
    assert histo.GetBinContent(13, 13) == 1
    assert histo.GetBinContent(3, 13) == 0  # 32.5 um is 1.625 pitches without the origin
    assert histo.Integral() == 1


# Deliberate change: the empty-pair return of ita_calibration dropped, so a
# weight with no finite pair still loads ROOT and writes an empty map.
def test_eta_calibration_with_no_paired_event_does_not_load_root(tmp_path, monkeypatch) -> None:
    device = SimpleNamespace(det_model="strip", read_ele_num=3, p_x=50.0, l_y=1000.0)
    statistics = WaveformStatistics(device, 3.0, 5.0)
    statistics.output_path = str(tmp_path)

    def no_root():
        raise AssertionError("zero paired events requested ROOT")

    monkeypatch.setattr(waveform_stats, "_root", no_root)

    summary = statistics.ita_calibration([float("nan")], [0.0], 20.0, "ita", "tag")

    assert summary == {"events": 0}
    assert not list(tmp_path.glob("ita*"))


# Deliberate change: the axis titles of the calibration map back to
# `Original x`/`Reconstructed x`, which the stage page no longer describes.
@pytest.mark.root
def test_eta_calibration_titles_the_documented_intra_cell_axes(tmp_path, monkeypatch) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH2F")

    statistics.ita_calibration([1.325], [11.25], 50.0, "ita", "tag")

    (histo,) = made
    assert histo.GetXaxis().GetTitle() == "True intra-cell offset [pitch]"
    assert histo.GetYaxis().GetTitle() == "Reconstructed intra-cell offset [pitch]"


# Deliberate change: the `None` filter of ita_calibration back to the
# reconstructed value alone (the pair of a None truth is then filled with a
# value of None), or a NaN truth kept.
@pytest.mark.root
def test_eta_calibration_leaves_out_an_event_without_a_true_or_a_reconstructed_offset(
    tmp_path, monkeypatch
) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH2F")

    summary = statistics.ita_calibration(
        [1.1, None, float("nan"), 2.1], [11.0, 21.0, 31.0, float("inf")], 20.0, "ita", "tag"
    )

    (histo,) = made
    assert summary == {"events": 1}
    assert histo.Integral() == 1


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
    assert axis.GetXbins().GetSize() == 31  # ten bins per strip of the three-strip device
    assert (axis.GetXmin(), axis.GetXmax()) == (low, np.nextafter(high, np.inf))
    assert histo.Integral() == len(values)
    assert histo.GetBinContent(histo.FindBin(max(values))) >= 1
    assert (histo.GetBinContent(0), histo.GetBinContent(31)) == (0, 0)


# Deliberate change: `min(low, top - least)` in bin_edges back to `low` (ROOT
# reports that bin edges must be in increasing order, and the larger value is
# in bin 31 of 30), or `4 * bins` there changed to `bins` (a bin is one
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
    edges = np.array([axis.GetBinLowEdge(k) for k in range(1, 32)])
    assert axis.GetXbins().GetSize() == 31 and np.all(np.diff(edges) > 0)
    assert histo.GetBinContent(30) == len(values)
    assert histo.Integral() == len(values)
    assert (histo.GetBinContent(0), histo.GetBinContent(31)) == (0, 0)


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


# Deliberate change: `n2_bin = 10*40` back (a three-strip device then takes
# 400 bins), or the bin count not capped at 1000.
@pytest.mark.root
@pytest.mark.parametrize("strips, bins", [(1, 20), (3, 30), (50, 500), (200, 1000)])
def test_the_bins_of_a_centre_histogram_follow_the_read_out_strips(tmp_path, monkeypatch, strips, bins) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")

    statistics.gravity_center_fill([0.0, 1.0], "gravity_center", "tag", electrodes_count=strips)

    (histo,) = made
    assert histo.GetXaxis().GetNbins() == bins


# Deliberate change: the finite filter of gravity_center_fill dropped, so a
# NaN takes the range and ROOT is handed edges that do not rise.
@pytest.mark.root
def test_a_centre_histogram_reports_its_sample_and_skips_an_empty_one(tmp_path, monkeypatch) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")

    summary = statistics.gravity_center_fill(
        [None, 1.0, float("nan"), 3.0, float("inf")], "gravity_center", "tag"
    )

    assert summary == {"events": 2, "mean": pytest.approx(2.0), "std": pytest.approx(1.0)}
    assert len(made) == 1
    assert statistics.gravity_center_fill([None, float("nan")], "gravity_center", "tag") == {"events": 0}
    assert len(made) == 1  # no figure for no sample


# Deliberate change: `figure_stem` ignored (the figure keeps `<tag>_<model>`
# and no `gravity_center_amplitude.png` is written), or `save_formats` not
# taken (the png is not there).
@pytest.mark.root
def test_a_figure_is_written_under_its_given_name_and_formats(tmp_path, monkeypatch) -> None:
    statistics, _ = _statistics(tmp_path, monkeypatch, "TH1F")

    statistics.gravity_center_fill(
        [0.0, 1.0, 2.0], "gravity_center", "tag", filename="gravity_center_amplitude", save_formats=("png", "pdf")
    )

    assert (tmp_path / "gravity_center_amplitude.png").is_file()
    assert (tmp_path / "gravity_center_amplitude.pdf").is_file()
    assert not (tmp_path / "tag_gravity_center.pdf").exists()


# Deliberate change: the `pitch_um` of the result dropped (no sigma_um), or
# the width not multiplied by the pitch.
@pytest.mark.root
def test_a_residual_fit_reports_its_width_in_pitches_and_micrometres(tmp_path, monkeypatch) -> None:
    statistics, _ = _statistics(tmp_path, monkeypatch, "TH1F")
    residuals = np.random.default_rng(3).normal(0.1, 0.05, 400)

    summary = statistics.gravity_center_error_fit(
        residuals, "gravity_center_error", "tag", filename="gravity_center_error_amplitude",
        save_formats=("png", "pdf"), pitch_um=20.0,
    )

    assert summary["events"] == 400
    assert summary["mean"] == pytest.approx(0.1, abs=0.01)
    assert summary["sigma"] == pytest.approx(0.05, rel=0.1)
    assert summary["sigma_um"] == pytest.approx(summary["sigma"] * 20.0)
    assert summary["sigma_error_um"] == pytest.approx(summary["sigma_error"] * 20.0)
    assert summary["pitch_um"] == 20.0
    assert (tmp_path / "gravity_center_error_amplitude.png").is_file()
    assert (tmp_path / "gravity_center_error_amplitude.pdf").is_file()


# Deliberate change: the sample minimum dropped, so a handful of residuals is
# fitted and drawn.
@pytest.mark.root
def test_a_residual_fit_needs_twenty_finite_values(tmp_path, monkeypatch) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")

    summary = statistics.gravity_center_error_fit([None] + [0.1] * 19 + [float("nan")], "model", "tag")

    assert summary == {"events": 19, "error": "19 residuals, fewer than 20"}
    assert not made
    assert not list(tmp_path.glob("*.pdf"))


# Deliberate change: the fit status and the sign of its width unchecked, so a
# fit without a positive width is reported as a result.
@pytest.mark.root
@pytest.mark.parametrize("fit_status, sigma", [(0, -1.0), (1, 0.1)])
def test_a_residual_fit_that_fails_is_not_a_result(tmp_path, monkeypatch, fit_status, sigma) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")

    def fake_fit(histo, low, high, *, status=None):
        if status is not None:
            status.append(fit_status)
        return None, 0.1, 0.1, sigma, 0.1

    monkeypatch.setattr(waveform_stats, "fit_data_normal", fake_fit)

    summary = statistics.gravity_center_error_fit(
        np.random.default_rng(11).normal(0.0, 0.1, 30), "model", "tag"
    )

    assert summary == {"events": 30, "error": "the Gaussian fit of the residual did not converge"}
    assert len(made) == 1  # the histogram the fit was taken of, and no figure
    assert not list(tmp_path.glob("*.pdf"))


# Deliberate change: the sample counted outside the fit window, so a sample of
# which ten values are in [mid - 1, mid + 1] reaches a fit.
@pytest.mark.root
def test_a_residual_fit_counts_the_values_in_its_window(tmp_path, monkeypatch) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")
    values = np.concatenate([np.full(10, 0.0), np.full(10, 2.0), np.full(10, 4.0)])

    summary = statistics.gravity_center_error_fit(values, "model", "tag")

    assert summary == {"events": 30, "error": "10 residuals in [1, 3], fewer than 20"}
    assert not made


# Deliberate change: a value repeated 30 times reaching the fit: its histogram
# has one filled bin and its width is no measurement.
@pytest.mark.root
def test_a_residual_fit_of_one_value_is_not_a_result(tmp_path, monkeypatch) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")

    summary = statistics.gravity_center_error_fit([0.1] * 30, "model", "tag")

    assert summary == {"events": 30, "error": "the residuals in [-0.9, 1.1] take one value"}
    assert not made


# Deliberate change: the filled bins of the window unchecked, so a sample in
# one bin of the hundred is fitted.
@pytest.mark.root
def test_a_residual_fit_of_one_bin_is_not_a_result(tmp_path, monkeypatch) -> None:
    statistics, made = _statistics(tmp_path, monkeypatch, "TH1F")

    summary = statistics.gravity_center_error_fit([0.0] * 29 + [0.001], "model", "tag")

    assert summary["events"] == 30
    assert summary["error"] == "the residuals in [-1, 1] fall in one bin"
    assert not made


# Deliberate change: the errors of the fit unchecked, so nan and inf are
# reported beside a mean and a width.
@pytest.mark.root
@pytest.mark.parametrize("mean_error, sigma_error", [(float("nan"), 0.1), (0.1, float("inf"))])
def test_a_residual_fit_whose_errors_are_not_finite_is_not_a_result(
    tmp_path, monkeypatch, mean_error, sigma_error
) -> None:
    statistics, _ = _statistics(tmp_path, monkeypatch, "TH1F")

    def fake_fit(histo, low, high, *, status=None):
        if status is not None:
            status.append(0)
        return None, 0.1, mean_error, 0.1, sigma_error

    monkeypatch.setattr(waveform_stats, "fit_data_normal", fake_fit)

    summary = statistics.gravity_center_error_fit(
        np.random.default_rng(12).normal(0.0, 0.1, 40), "model", "tag"
    )

    assert summary["events"] == 40
    assert summary["error"] == "the Gaussian fit of the residual did not converge"
    assert not list(tmp_path.glob("*.pdf"))


def _open_canvases() -> int:
    canvases = ROOT.gROOT.GetListOfCanvases()
    return 0 if canvases is None else canvases.GetEntries()


def _canvas_named(name):
    canvases = ROOT.gROOT.GetListOfCanvases()
    if canvases is None:
        return None
    for canvas in canvases:
        if canvas.GetName() == name:
            return canvas
    return None


# Deliberate change: `Fit` without "N" (ROOT draws the fit into a default c1
# canvas of its own, which stays open), or the canvas not closed without its
# figure: the process keeps a canvas of every strip fit.
@pytest.mark.root
def test_a_strip_figure_closes_its_canvas(tmp_path, monkeypatch) -> None:
    statistics, _ = _statistics(tmp_path, monkeypatch, "TH1F")
    existing = _canvas_named("c1")
    if existing is not None:
        existing.Close()
    values = np.random.default_rng(4).normal(0.0, 0.1, 200)
    before = _open_canvases()

    statistics.gravity_center_error_fit(values, "model", "tag", filename="fit")

    assert _open_canvases() == before
    assert _canvas_named("c1") is None


# Deliberate change: `gROOT.SetBatch(True)` left on after the figure, so the
# process that draws a figure cannot show another.
@pytest.mark.root
def test_a_strip_figure_leaves_the_batch_mode_as_it_was(tmp_path, monkeypatch) -> None:
    statistics, _ = _statistics(tmp_path, monkeypatch, "TH1F")
    values = np.random.default_rng(6).normal(0.0, 0.1, 200)
    previous = ROOT.gROOT.IsBatch()
    try:
        ROOT.gROOT.SetBatch(False)
        statistics.gravity_center_fill(values, "model", "tag", filename="fill")
        assert not ROOT.gROOT.IsBatch()

        ROOT.gROOT.SetBatch(True)
        statistics.gravity_center_error_fit(values, "model", "tag", filename="fit")
        assert ROOT.gROOT.IsBatch()
    finally:
        ROOT.gROOT.SetBatch(previous)


# Deliberate change: the canvas named "c1" again, so the second figure
# replaces the canvas of the first.
@pytest.mark.root
def test_each_strip_figure_gets_a_canvas_name_of_its_own(tmp_path, monkeypatch) -> None:
    statistics, _ = _statistics(tmp_path, monkeypatch, "TH1F")
    names = []
    original = waveform_stats._canvas

    def recorded():
        canvas = original()
        names.append(canvas.GetName())
        return canvas

    monkeypatch.setattr(waveform_stats, "_canvas", recorded)
    values = np.random.default_rng(7).normal(0.0, 0.1, 200)

    statistics.gravity_center_fill(values, "model", "tag", filename="a")
    statistics.ita_calibration(values, values * 20.0, 20.0, "model", "tag", filename="b")

    assert len(names) == 2
    assert len(set(names)) == 2


# Deliberate change: ignore `getattr(my_d, "electrodes", None)` in
# WaveformStatistics.__init__ (ilgad_planar raises ValueError), or mutate
# `my_d.read_ele_num` in place on the passed device.
def test_waveform_statistics_uses_electrodes_and_does_not_mutate_device() -> None:
    pad_like = SimpleNamespace(det_model="ilgad_planar", electrodes="pad", l_x=1000.0, l_y=1000.0)
    stats = WaveformStatistics(pad_like, 3.0e-3, 5.0e-3)
    assert stats.read_ele_num == 1
    assert not hasattr(pad_like, "read_ele_num")
    assert stats.pitch_x == 1000.0 and stats.pitch_y == 1000.0

    strip_like = SimpleNamespace(
        det_model="3d_strip_custom", electrodes="strip", read_ele_num=4, p_x=80.0, l_y=2000.0
    )
    strip_stats = WaveformStatistics(strip_like, 3.0e-3, 5.0e-3)
    assert strip_stats.read_ele_num == 4
    assert strip_stats.pitch_x == 80.0 and strip_stats.pitch_y == 2000.0


# Deliberate change: drop `/ scale` when returning SI parameters from
# amplitude_fit (mpv and xi come back 1e15 times too large), or drop
# `LANDAU_PEAK * sigma` in fit_data_landau (mpv equals location).
@pytest.mark.root
def test_amplitude_fit_recovers_landau_mpv_and_xi_in_si_units(tmp_path, check_root_figure) -> None:
    true_mpv_fc = 24.0
    true_xi_fc = 3.5
    true_location_fc = true_mpv_fc - LANDAU_PEAK * true_xi_fc
    rand = ROOT.TRandom3(42)
    samples_c = [rand.Landau(true_location_fc, true_xi_fc) * 1e-15 for _ in range(5000)]
    # restrict extreme Landau high-tail outliers so 100 bins resolve the peak cleanly
    samples_c = [val for val in samples_c if val < 120.0e-15]
    samples_c.extend([None, float("nan"), float("inf"), -float("inf")])

    device = SimpleNamespace(electrodes="pad", l_x=1000.0, l_y=1000.0)
    stats = WaveformStatistics(device, 3.0e-3, 5.0e-3)
    stats.output_path = str(tmp_path)

    fitted = stats.amplitude_fit(
        samples_c,
        "charge",
        "landau",
        scale=1e15,
        unit="fC",
        x_title="Collected charge [fC]",
        filename="landau_charge",
        save_formats=("png", "pdf", "root"),
    )

    assert fitted["events"] > 4500
    assert fitted["mpv"] == pytest.approx(true_mpv_fc * 1e-15, rel=0.04)
    assert fitted["xi"] == pytest.approx(true_xi_fc * 1e-15, rel=0.08)
    assert fitted["location"] == pytest.approx(
        fitted["mpv"] - LANDAU_PEAK * fitted["xi"], rel=1e-6
    )
    check_root_figure(tmp_path, "landau_charge")

    # 60 events in 100 bins: no bin is 30 times the lowest one, so the count
    # axis stays linear and its ticks are integers.
    sparse = stats.amplitude_fit(
        samples_c[:60],
        "charge",
        "landau",
        scale=1e15,
        unit="fC",
        x_title="Collected charge [fC]",
        filename="landau_sparse",
        save_formats=("png", "pdf", "root"),
    )
    assert sparse["events"] == 60
    check_root_figure(tmp_path, "landau_sparse")

    too_few = stats.amplitude_fit(
        [1e-15] * 10 + [None, float("nan")],
        "charge",
        "landau",
        filename="landau_too_few",
        save_formats=("png",),
    )
    assert too_few["events"] == 10 and "fewer than 20" in too_few["error"]
    assert not (tmp_path / "landau_too_few.png").exists()


# Deliberate change: drop `/ x_scale` in time_resolution_fit (sigma returns in ps
# instead of s), or replace `_finite_values` with `remove_none` (NaN/Inf fails bin_edges).
@pytest.mark.root
def test_time_resolution_fit_recovers_sigma_in_seconds_and_filters_nonfinite(tmp_path) -> None:
    rng = np.random.default_rng(19)
    true_sigma_s = 35.0e-12
    values = list(rng.normal(2.5e-10, true_sigma_s, 3000))
    values.extend([None, float("nan"), float("inf"), -float("inf")])

    device = SimpleNamespace(electrodes="pad", l_x=1000.0, l_y=1000.0)
    stats = WaveformStatistics(device, 3.0e-3, 5.0e-3)
    stats.output_path = str(tmp_path)

    fitted = stats.time_resolution_fit(
        values,
        "CFD50",
        "binned",
        x_scale=1e12,
        x_title="CFD50 - truth [ps]",
        filename="binned_cfd50",
        save_formats=("png", "pdf"),
    )

    assert fitted["events"] == 3000
    assert fitted["mean"] == pytest.approx(2.5e-10, abs=5e-12)
    assert fitted["sigma"] == pytest.approx(true_sigma_s, rel=0.10)
    assert (tmp_path / "binned_cfd50.png").is_file()
    assert (tmp_path / "binned_cfd50.pdf").is_file()

    too_few = stats.time_resolution_fit(
        [1e-10] * 15 + [None, float("nan")],
        "ToA",
        "binned",
        filename="binned_too_few",
        save_formats=("png",),
    )
    assert too_few["events"] == 15 and "fewer than 20" in too_few["error"]
    assert not (tmp_path / "binned_too_few.png").exists()


# Deliberate change: the drawn objects of a single-channel figure held in a
# temporary list, which Python frees before the save: the legend leaves the
# canvas and the figure is written without it.
@pytest.mark.root
def test_a_single_channel_time_fit_is_saved_with_its_legend(tmp_path) -> None:
    values = list(np.random.default_rng(23).normal(2.5e-10, 35.0e-12, 500))
    stats = WaveformStatistics(SimpleNamespace(electrodes="pad", l_x=1000.0, l_y=1000.0), 3.0e-3, 5.0e-3)
    stats.output_path = str(tmp_path)

    fitted = stats.time_resolution_fit(values, "CFD50", "binned", filename="legend", save_formats=("root",))

    assert "error" not in fitted
    saved = ROOT.TFile.Open(str(tmp_path / "legend.root"))
    try:
        canvas = saved.Get(saved.GetListOfKeys().At(0).GetName())
        kinds = [primitive.ClassName() for primitive in canvas.GetListOfPrimitives()]
    finally:
        saved.Close()
    assert "TLegend" in kinds


# Deliberate change: hardcode `ROOT.TH1I("", "", 11, 0, 11)` in cluster_size_fill
# (sizes >= 11 fall into overflow bin 12 and are omitted from Integral()).
@pytest.mark.root
def test_cluster_size_fill_handles_clusters_above_ten_without_overflow(tmp_path, monkeypatch) -> None:
    made = []
    original = ROOT.TH1I

    def recorded(*arguments):
        made.append(original(*arguments))
        return made[-1]

    monkeypatch.setattr(waveform_stats.ROOT, "TH1I", recorded)
    device = SimpleNamespace(electrodes="strip", read_ele_num=20, p_x=50.0, l_y=1000.0)
    stats = WaveformStatistics(device, 3.0e-3, 5.0e-3)
    stats.output_path = str(tmp_path)

    sizes = [1, 2, 5, 11, 14, 15, None, float("nan")]
    summary = stats.cluster_size_fill(
        sizes,
        "cluster_size",
        "cluster",
        filename="cluster_size",
        save_formats=("png", "pdf"),
        x_title="Cluster size",
    )

    (histo,) = made
    axis = histo.GetXaxis()
    assert axis.GetNbins() == 17 and axis.GetXmax() == 17.0
    assert histo.Integral() == 6
    assert histo.GetBinContent(axis.GetNbins() + 1) == 0
    assert summary["events"] == 6
    assert summary["mean"] == pytest.approx(8.0)
    assert summary["std"] == pytest.approx(float(np.std([1, 2, 5, 11, 14, 15], ddof=1)))
    assert (tmp_path / "cluster_size.png").is_file()
    assert (tmp_path / "cluster_size.pdf").is_file()

    assert stats.cluster_size_fill([], "cluster_size", "cluster") == {"events": 0}


# Deliberate change: drop the `x2_min <= float(mpv_scaled) <= x2_max` guard in
# `amplitude_fit` (the threshold-cut Landau sample converges with `status == 0`
# and `xi > 0`, writing a spurious below-threshold MPV without `error`).
@pytest.mark.root
def test_amplitude_fit_rejects_divergent_or_out_of_range_landau_without_plotting(tmp_path) -> None:
    rand = ROOT.TRandom3(42)
    raw = [rand.Landau(5.0, 2.0) for _ in range(5000)]
    # Threshold-cut Landau tail (>= 10 mV): ROOT fit converges with status=0,
    # xi > 0, but extrapolates MPV below x2_min (~7.58 mV < 10 mV).
    truncated_v = np.array([val * 1e-3 for val in raw if 10.0 <= val <= 80.0], dtype="float64")

    device = SimpleNamespace(electrodes="pad", l_x=1000.0, l_y=1000.0)
    stats = WaveformStatistics(device, 3.0e-3, 10.0e-3)
    stats.output_path = str(tmp_path)

    res = stats.amplitude_fit(
        truncated_v,
        "amplitude",
        "landau",
        scale=1e3,
        unit="mV",
        filename="landau_truncated",
        save_formats=("png", "pdf"),
    )

    assert res["events"] == len(truncated_v)
    assert "error" in res
    assert "outside data range" in res["error"]
    assert "mpv" not in res
    assert not (tmp_path / "landau_truncated.png").exists()
    assert not (tmp_path / "landau_truncated.pdf").exists()


@pytest.mark.root
def test_fit_methods_reject_nonzero_status_and_nonpositive_width_and_draw_prints_errors(
    tmp_path, monkeypatch, capsys
) -> None:
    device = SimpleNamespace(electrodes="pad", l_x=1000.0, l_y=1000.0)
    stats = WaveformStatistics(device, 3.0e-3, 5.0e-3)
    stats.output_path = str(tmp_path)

    dummy_func = ROOT.TF1("dummy", "gaus", 0.0, 1.0)
    monkeypatch.setattr(
        waveform_stats,
        "_fit_data_normal",
        lambda histo, lo, hi: (dummy_func, 0.5, 0.1, -0.2, 0.05, 0),
    )
    neg_sigma = stats.time_resolution_fit(
        np.linspace(1e-10, 2e-10, 30),
        "ToA",
        "binned",
        filename="bad_gaus",
        save_formats=("png",),
    )
    assert neg_sigma["events"] == 30 and "non-positive sigma" in neg_sigma["error"]
    assert not (tmp_path / "bad_gaus.png").exists()

    monkeypatch.setattr(
        waveform_stats,
        "_fit_data_normal",
        lambda histo, lo, hi: (dummy_func, 0.5, 0.1, 0.2, 0.05, 4),
    )
    bad_status_gaus = stats.time_resolution_fit(
        np.linspace(1e-10, 2e-10, 30),
        "ToA",
        "binned",
        filename="bad_status_gaus",
        save_formats=("png",),
    )
    assert bad_status_gaus == {"events": 30, "error": "Gaussian fit failed with status 4"}
    assert not (tmp_path / "bad_status_gaus.png").exists()

    monkeypatch.setattr(
        waveform_stats,
        "_fit_data_landau",
        lambda histo, lo, hi: (dummy_func, 5.0, 0.1, 1.0, 0.05, 3),
    )
    bad_status_landau = stats.amplitude_fit(
        np.linspace(1.0, 10.0, 30),
        "charge",
        "landau",
        filename="bad_status_landau",
        save_formats=("png",),
    )
    assert bad_status_landau == {"events": 30, "error": "Landau fit failed with status 3"}
    assert not (tmp_path / "bad_status_landau.png").exists()

    monkeypatch.undo()
    stats.data = {
        "ToA": [1e-9],
        "CFD50": [1e-9],
        "charge": [1e-14],
        "amplitude": [1e-2],
        "ToT": [1e-9],
        "gravity_center_ToT": [],
        "gravity_center_amplitude": [],
        "gravity_center_charge": [],
        "cluster_size_ToT": [],
        "cluster_size_amplitude": [],
        "cluster_charge": [],
        "gravity_center_ToT_error": [],
        "gravity_center_amplitude_error": [],
        "gravity_center_charge_error": [],
        "original_x": [],
    }
    stats.draw(tmp_path / "draw_err", "tag")
    out = capsys.readouterr().out
    assert "ToA: 1 values, fewer than 20" in out
    assert "CFD50: 1 values, fewer than 20" in out
    assert "charge: 1 values, fewer than 20" in out


def test_waveform_statistics_init_does_not_call_root(monkeypatch) -> None:
    def fail_root():
        raise AssertionError("ROOT should not be imported on __init__")

    monkeypatch.setattr(waveform_stats, "_root", fail_root)
    device = SimpleNamespace(electrodes="pad", l_x=1000.0, l_y=1000.0)
    stats = WaveformStatistics(device, 3.0e-3, 5.0e-3)
    assert stats.read_ele_num == 1


# Deliberate change: drop `_root()` in any of the three strip methods so they
# read bare `ROOT` after `__init__` stopped importing it (NameError).
@pytest.mark.root
@pytest.mark.parametrize("method", ["gravity_center_fill", "gravity_center_error_fit", "ita_calibration"])
def test_strip_methods_import_root_lazily_without_touching_module_root(tmp_path, method) -> None:
    source_root = Path(__file__).resolve().parents[3] / "src"
    script = """
import sys
from pathlib import Path
from types import SimpleNamespace
import numpy as np
from raser.core.analysis.waveform_stats import WaveformStatistics

assert "ROOT" not in sys.modules
device = SimpleNamespace(electrodes="strip", read_ele_num=3, p_x=20.0, l_y=1000.0)
stats = WaveformStatistics(device, 3.0e-3, 5.0e-3)
out = Path(sys.argv[1])
stats.output_path = str(out)
method = sys.argv[2]
if method == "gravity_center_fill":
    res = stats.gravity_center_fill([0.0, 1.0, 2.0], "gc", "tag", save_formats=("png",))
    assert res["events"] == 3
elif method == "gravity_center_error_fit":
    vals = np.random.default_rng(1).normal(0.0, 0.1, 40)
    res = stats.gravity_center_error_fit(vals, "gc_err", "tag", save_formats=("png",))
    assert res["events"] == 40
elif method == "ita_calibration":
    res = stats.ita_calibration([0.2, 1.1], [14.0, 32.0], 20.0, "ita", "tag", save_formats=("png",))
    assert res["events"] == 2
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), method],
        env={**os.environ, "PYTHONPATH": str(source_root)},
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


# Deliberate change: a default put in place of an empty `save_formats` in one
# of the five methods (`save_formats or ("png", "pdf", "root")`): that method
# writes files nobody asked for.
@pytest.mark.root
def test_methods_given_no_format_fit_and_fill_without_writing_a_file(tmp_path) -> None:
    rand = ROOT.TRandom3(42)
    device = SimpleNamespace(electrodes="strip", l_x=400.0, l_y=1000.0, read_ele_num=5, p_x=80.0)
    stats = WaveformStatistics(device, 3.0e-3, 5.0e-3)
    stats.output_path = str(tmp_path)
    charges = [value for value in (rand.Landau(24.0, 3.5) for _ in range(5000)) if value < 120.0]
    times = [rand.Gaus(0.0, 30.0) for _ in range(2000)]
    truth = np.array([rand.Uniform(2.0, 3.0) for _ in range(2000)])
    measured = truth + np.array([rand.Gaus(0.0, 0.05) for _ in range(2000)])

    landau = stats.amplitude_fit(charges, "charge", "landau", save_formats=())
    timing = stats.time_resolution_fit(times, "CFD50", "binned", save_formats=())
    centre = stats.gravity_center_fill(list(measured), "gravity_center", "strip", save_formats=())
    residual = stats.gravity_center_error_fit(
        list(measured - truth), "gravity_center_error", "strip", save_formats=(), pitch_um=80.0
    )
    eta = stats.ita_calibration(list(truth), list(measured), 80.0, "eta_calibration", "strip", save_formats=())

    assert landau["xi"] == pytest.approx(3.5, rel=0.08)
    assert timing["sigma"] == pytest.approx(30.0, rel=0.08)
    assert centre["events"] == 2000 and centre["mean"] == pytest.approx(2.5, abs=0.03)
    assert residual["sigma_um"] == pytest.approx(0.05 * 80.0, rel=0.1)
    assert eta["events"] == 2000
    assert not list(tmp_path.iterdir())
