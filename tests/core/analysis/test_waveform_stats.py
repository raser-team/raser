import numpy as np
import pytest
import ROOT

from raser.core.analysis.waveform_stats import calibration_histogram, landau_mpv

pytestmark = pytest.mark.root


def test_the_landau_mpv_is_the_peak_of_root_landau() -> None:
    location, scale = 30.0, 2.0
    xs = np.linspace(location - scale, location, 20001)
    values = np.array(
        [ROOT.TMath.Landau(float(x), location, scale) for x in xs]
    )

    peak = float(xs[int(np.argmax(values))])

    assert landau_mpv(location, scale) == pytest.approx(peak, abs=xs[1] - xs[0])
    assert landau_mpv(location, scale) == pytest.approx(
        location - 0.222783 * scale
    )


def test_the_calibration_histogram_covers_both_axes_from_minus_to_plus_half() -> (
    None
):
    histo = calibration_histogram()

    for axis in (histo.GetXaxis(), histo.GetYaxis()):
        assert (axis.GetXmin(), axis.GetXmax()) == (-0.5, 0.5)
