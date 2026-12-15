import numpy as np
import pytest

from raser.core.analysis.pixel_position import incident_pixels
from raser.core.analysis.pixel_position import mean_by_pixel
from raser.core.analysis.pixel_position import shared_fraction
from raser.core.device.build_device import Detector


# Deliberate change: the array taken to start at x = 0, y = 0 instead of at
# (l - n p) / 2; or the points outside it clipped to the edge pixels.
def test_a_point_lies_in_the_pixel_measured_from_the_edge_of_the_array() -> None:
    # 3 x 3 pixels of 20 um in a device of 58 um: the array starts at -1 um
    device = Detector("SCIPP-DJ-LGAD-3x3-pixel")
    x = np.array([-0.5, 19.5, 38.9, 39.1, 58.9, 59.1, -1.1, np.nan, 10.0])
    y = np.array([0.0, 39.5, 10.0, 10.0, 58.9, 10.0, 10.0, 10.0, np.inf])

    i_x, i_y = incident_pixels(x, y, device)

    assert i_x.tolist() == [0, 1, 1, 2, 2, -1, -1, -1, -1]
    assert i_y.tolist() == [0, 2, 0, 0, 2, -1, -1, -1, -1]


def test_incident_pixels_refuse_x_and_y_of_different_lengths() -> None:
    with pytest.raises(ValueError, match=r"x has shape \(2,\), y \(3,\)"):
        incident_pixels(np.zeros(2), np.zeros(3), Detector("SCIPP-DJ-LGAD-3x3-pixel"))


# Deliberate change: the sum divided by the events of the whole array, or
# the events without a value counted in the mean of their pixel.
def test_the_mean_of_a_pixel_is_over_its_own_events_with_a_value() -> None:
    i_x = np.array([0, 0, 0, 1, 1, -1, 1])
    i_y = np.array([1, 1, 1, 0, 0, -1, 1])
    values = np.array([1.0, 2.0, 6.0, 4.0, np.nan, 100.0, np.nan])

    events, mean = mean_by_pixel(i_x, i_y, values, 2, 2)

    assert events.tolist() == [[0, 3], [1, 0]]
    assert mean[0, 1] == pytest.approx(3.0)
    assert mean[1, 0] == pytest.approx(4.0)
    assert np.isnan(mean[0, 0]) and np.isnan(mean[1, 1])


# Deliberate change: the fraction taken over every pixel of the row, so that
# a pixel outside the cluster adds to the sum; or the seed amplitude itself
# given instead of what is left of it.
def test_the_shared_fraction_is_what_the_cluster_holds_off_its_seed() -> None:
    amplitudes = np.array(
        [
            [10.0e-3, 0.0, 0.0, 0.0],
            [6.0e-3, 2.0e-3, 0.0, 9.0e-3],
            [3.0e-3, 5.0e-3, 2.0e-3, 0.0],
        ]
    )
    in_cluster = np.array(
        [
            [True, False, False, False],
            [True, True, False, False],
            [True, True, True, False],
        ]
    )
    seed = np.array([0, 0, 1])

    shared = shared_fraction(amplitudes, in_cluster, seed)

    assert shared[0] == 0.0
    assert shared[1] == pytest.approx(2.0 / 8.0)
    assert shared[2] == pytest.approx(5.0 / 10.0)


def test_the_shared_fraction_refuses_a_seed_outside_its_cluster_and_an_empty_cluster() -> None:
    amplitudes = np.array([[4.0e-3, 6.0e-3]])
    with pytest.raises(ValueError, match="a seed pixel is not in its cluster"):
        shared_fraction(amplitudes, np.array([[True, False]]), np.array([1]))
    with pytest.raises(ValueError, match="a cluster has no positive amplitude"):
        shared_fraction(np.zeros((1, 2)), np.array([[True, False]]), np.array([0]))
