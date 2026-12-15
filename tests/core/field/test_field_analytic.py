from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.device.geometry import channel_index
from raser.core.device.geometry import electrode_under
from raser.core.field.simple import AnalyticStripPixelField
from raser.core.field.simple import LinearDepletionField1D
from raser.core.field.simple import strip_pixel_field_from_detector


@pytest.mark.parametrize("from_implants", [True, False])
def test_an_unbiased_sensor_has_no_field_and_a_small_bias_only_a_small_one(
    from_implants,
):
    z = np.linspace(0.0, 50.0, 11)
    unbiased = LinearDepletionField1D(
        50.0, 0.0, 30.0, deplete_from_implants=from_implants
    )
    assert np.array_equal(unbiased.get_e_field_z_many(z), np.zeros_like(z))

    small = LinearDepletionField1D(
        50.0, 1e-6, 30.0, deplete_from_implants=from_implants
    )
    partial = LinearDepletionField1D(
        50.0, 10.0, 30.0, deplete_from_implants=from_implants
    )
    small_field = small.get_e_field_z_many(z)
    partial_field = partial.get_e_field_z_many(z)
    assert 0.0 < np.max(small_field) < 1e-3 * np.max(partial_field)
    # the field sits on the implant side and leaves the far side undepleted
    implant, far = (-1, 0) if from_implants else (0, -1)
    assert partial_field[implant] > 0.0
    assert partial_field[far] == 0.0


def test_an_unbiased_sensor_still_needs_its_depletion_voltage():
    detector = SimpleNamespace(det_model="planar", voltage=0.0, l_x=50, l_y=50, l_z=50)
    with pytest.raises(ValueError, match="depletion_voltage must be non-zero"):
        strip_pixel_field_from_detector(detector)


@pytest.mark.parametrize(
    "biased, readout_minus_ground", [("readout", -50.0), ("ground", 50.0)]
)
def test_the_analytic_column_keeps_the_bias_of_the_device(biased, readout_minus_ground):
    detector = Detector("3d_column_series")
    detector.bias = {"electrode": biased, "voltage": -50.0}
    column = strip_pixel_field_from_detector(detector)

    surface = (28.0, 25.0, 50.0)  # the readout column surface where phi_w = 1
    corner = (0.0, 0.0, 50.0)  # the centre of a ground column
    difference = column.get_potential(*surface) - column.get_potential(*corner)
    assert difference == pytest.approx(readout_minus_ground, rel=1e-9)
    assert column.get_w_p(*surface, 0) == pytest.approx(1.0)

    # the field points from the higher to the lower of the two electrodes
    e_x, e_y, _ = column.get_e_field(15.0, 15.0, 50.0)
    towards_readout = e_x * 10.0 + e_y * 10.0
    assert np.sign(towards_readout) == -np.sign(readout_minus_ground)


@pytest.mark.parametrize("name, centre", [("top2", (9.0, 29.0)), ("top4", (29.0, 9.0))])
def test_each_analytic_pixel_is_centred_where_the_device_table_puts_it(name, centre):
    detector = Detector("SCIPP-DJ-LGAD-3x3-pixel")
    pixels = strip_pixel_field_from_detector(detector)
    index = [contact["name"] for contact in detector.read_out_contact].index(name)
    assert index == channel_index(*electrode_under(*centre, detector), detector)

    surface = detector.l_z
    assert pixels.get_w_p(*centre, surface, index) == pytest.approx(1.0, abs=1e-6)
    mirrored = (centre[1], centre[0])
    assert pixels.get_w_p(*mirrored, surface, index) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize(
    "name, centre, indices",
    [
        ("SCIPP-DJ-LGAD-3-strip", (30.0, 2500.0), (0, 1, 2)),
        ("TAICHU3", (750.0, 750.0), (0, 1, 2)),
    ],
)
def test_a_single_listed_electrode_stays_in_the_centre_whatever_its_index(
    name, centre, indices
):
    detector = Detector(name)
    assert len(detector.read_out_contact) == 1
    field = strip_pixel_field_from_detector(detector)

    surface = detector.l_z
    for index in indices:
        assert field.get_w_p(*centre, surface, index) == pytest.approx(1.0, abs=1e-6)
    # an offset moves the electrode once, not once more per index
    assert field.get_w_p(
        centre[0] + 20.0, centre[1], surface, 1, offset=(20.0, 0.0)
    ) == pytest.approx(1.0, abs=1e-6)


def test_the_series_terms_keep_their_place_among_the_positional_arguments():
    # thickness, bias, depletion, pitch_x, pitch_y, sensor_x, sensor_y, dimension,
    # doping, deplete_from_implants, central_electrode, weighting_series_terms
    strips = AnalyticStripPixelField(
        50.0, -200.0, 200.0, 20.0, None, 60.0, 5000.0, 2, 1.0e12, True, True, 20
    )
    assert strips.weighting_series_terms == 20
    for x in (10.0, 30.0, 50.0):
        expected = 1.0 if x == 30.0 else 0.0
        assert strips.get_w_p(x, 2500.0, 50.0, 1) == pytest.approx(expected, abs=1e-6)


def test_several_analytic_electrodes_need_their_count():
    with pytest.raises(
        ValueError, match="electrodes_x must be a positive integer count"
    ):
        AnalyticStripPixelField(50.0, -200.0, 200.0, 20.0, central_electrode=False)
    # a count that is no positive integer would move the centres of the strips
    for count in (3.5, 3.0, True, 0, float("nan"), float("inf")):
        with pytest.raises(
            ValueError,
            match=rf"electrodes_x must be a positive integer count .* not {count!r}",
        ):
            AnalyticStripPixelField(
                50.0,
                -200.0,
                200.0,
                20.0,
                None,
                60.0,
                5000.0,
                central_electrode=False,
                electrodes_x=count,
            )
    with pytest.raises(
        ValueError, match="electrodes_y must be a positive integer count"
    ):
        AnalyticStripPixelField(
            50.0,
            -200.0,
            200.0,
            20.0,
            20.0,
            60.0,
            60.0,
            3,
            central_electrode=False,
            electrodes_x=3,
        )
    strips = AnalyticStripPixelField(
        50.0,
        -200.0,
        200.0,
        20.0,
        None,
        60.0,
        5000.0,
        central_electrode=False,
        electrodes_x=3,
    )
    assert [strips.get_w_p(x, 2500.0, 50.0, 1) for x in (10.0, 30.0, 50.0)] == (
        pytest.approx([0.0, 1.0, 0.0], abs=1e-6)
    )


def test_the_factory_checks_the_counts_of_the_device_before_using_them():
    name = "SCIPP-DJ-LGAD-3x3-pixel"
    detector = Detector(name, {**device_json(name), "x_ele_num": 3})
    field = strip_pixel_field_from_detector(detector)
    top2 = [contact["name"] for contact in detector.read_out_contact].index("top2")
    # the second pixel of the first column is centred at (9, 29) um
    assert field.get_w_p(9.0, 29.0, detector.l_z, top2) == pytest.approx(1.0)
    # truncating 2.9 to 2 or reading True as 1 would move that pixel
    for count in (3.5, 2.9, True, "3"):
        detector = Detector(name, {**device_json(name), "x_ele_num": count})
        with pytest.raises(
            ValueError, match=r"electrodes_x must be a positive integer count"
        ):
            strip_pixel_field_from_detector(detector)


def test_a_strip_field_takes_only_the_integer_one_for_its_row():
    def strips(rows):
        return AnalyticStripPixelField(
            50.0,
            -200.0,
            200.0,
            20.0,
            None,
            60.0,
            5000.0,
            central_electrode=False,
            electrodes_x=3,
            electrodes_y=rows,
        )

    for rows in (None, 1, np.int64(1)):
        assert strips(rows).get_w_p(30.0, 2500.0, 50.0, 1) == pytest.approx(
            1.0, abs=1e-6
        )
    for bad in (True, 1.0, 1 + 0j, 2):
        with pytest.raises(ValueError):
            strips(bad)
