import math

import numpy as np
import pytest
import ROOT

from raser.core.analysis.waveform_stats import (
    calibration_histogram,
    calibration_offset,
    landau_mpv,
)

pytestmark = pytest.mark.root


def test_the_landau_mpv_is_the_peak_of_root_landau() -> None:
    location, scale = 30.0, 2.0
    xs = np.linspace(location - scale, location, 20001)
    values = np.array([ROOT.TMath.Landau(float(x), location, scale) for x in xs])

    peak = float(xs[int(np.argmax(values))])

    assert landau_mpv(location, scale) == pytest.approx(peak, abs=xs[1] - xs[0])
    assert landau_mpv(location, scale) == pytest.approx(location - 0.222783 * scale)


def test_the_calibration_histogram_covers_both_axes_from_minus_to_plus_half() -> None:
    histo = calibration_histogram()

    for axis in (histo.GetXaxis(), histo.GetYaxis()):
        assert (axis.GetXmin(), axis.GetXmax()) == (-0.5, 0.5)


def test_an_offset_of_half_a_cell_lands_in_the_first_visible_bin() -> None:
    assert calibration_offset(0.5) == -0.5
    assert calibration_offset(-0.5) == -0.5
    assert calibration_offset(0.4999) == pytest.approx(0.4999)

    histo = calibration_histogram()
    histo.Fill(calibration_offset(0.5), 0.0)

    assert histo.GetEntries() == 1
    assert histo.Integral() == 1
    xbin = histo.GetXaxis().FindBin(-0.499)
    assert histo.GetBinContent(xbin, histo.GetYaxis().FindBin(0.0)) == 1


def test_calibration_offset_preserves_near_half_and_large_integers() -> None:
    near_half = math.nextafter(0.5, 0.0)
    assert calibration_offset(near_half) == near_half

    big = 4503599627370497.0
    assert calibration_offset(big) == 0.0
    assert calibration_offset(-big) == 0.0

    histo = calibration_histogram()
    histo.Fill(calibration_offset(near_half), 0.0)
    assert histo.GetEntries() == 1
    assert histo.Integral() == 1
    assert histo.GetXaxis().FindBin(near_half) == 20
    assert histo.GetBinContent(20, 11) == 1

    histo = calibration_histogram()
    histo.Fill(calibration_offset(big), calibration_offset(-big))
    histo.Fill(calibration_offset(0.4999), 0.0)
    assert histo.GetEntries() == 2
    assert histo.Integral() == 2
    assert histo.GetBinContent(11, 11) == 1
    assert histo.GetBinContent(20, 11) == 1
