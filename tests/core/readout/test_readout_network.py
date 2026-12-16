import json

import numpy as np
import pytest
from readout_pwl import pwl_sources

from raser.core.current.cal_current import electrode_names
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.field.circuit_parameters import device_row
from raser.core.field.device_circuit import DeviceCircuit
from raser.core.readout.network import admittance, impulse_response
from raser.core.field.resistive_layer import shares

pytestmark = pytest.mark.ngspice

# every read-out on 50 Ohm, through a wire
WIRE = {
    "ports": {"in": "a", "out": "b"},
    "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
}
LOAD = {
    "ports": {"in": "a"},
    "elements": {"R1": {"between": ["a", "0"], "ohm": 50.0}},
}
ON_THE_LOAD = {"stages": {"wire": WIRE}, "load": LOAD}
DT_S = 10e-12
# a layer of 1 kOhm a square, 1000 um long: 1 Ohm per um across it
SHEET_OHM, LENGTH_UM = 1000.0, 1000.0


def _device(**layer):
    """A device of 20 RC nodes 10 um wide and 1000 um long on 200 um, 12.3 fF
    each, with strips on the RC nodes 2 to 4 (20 to 50 um) and 15 to 17 (150 to
    180 um) of its resistive layer. Over keys of the device file give the
    halved RC nodes, as 40 RC nodes of 5 um with 6.15 fF each."""
    return _build({}, layer)


def _half_rc_nodes(**layer):
    return _build(
        {
            "read_ele_num": 40,
            "p_x": 5,
            "capacitance_pF": 0.00615,
        },
        layer,
        strips={"left": [4, 9], "right": [30, 35]},
    )


def _build(over, layer, strips=None):
    content = json.loads(device_file("SiC_DC-RSD_strip").read_text(encoding="utf-8"))
    return Detector(
        "SiC_DC-RSD_strip",
        {
            **content,
            "read_ele_num": 20,
            "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "node"}],
            "p_x": 10,
            "l_x": 200,
            "l_y": 1000,
            "capacitance_pF": 0.0123,
            **over,
            "resistive_layer": {
                "strips": strips or {"left": [2, 4], "right": [15, 17]},
                **layer,
            },
        },
    )


def _response(my_d, points_um):
    """Voltage [V] of the strips, shape (points, strips, bins), for 1 fC on
    each point."""
    rc_nodes = electrode_names(my_d.read_out_contact, my_d.read_ele_num)
    circuit, _ = device_row(my_d, rc_nodes)
    return impulse_response(my_d, circuit, ON_THE_LOAD, points_um, dt=DT_S)


def _charges(voltage):
    """Charge [fC] through the 50 Ohm load of each read-out."""
    return voltage.sum(axis=-1) * DT_S / 50.0 * 1e15


def _layer_ohm(um):
    """Resistance of the layer across um of it."""
    return SHEET_OHM * um / LENGTH_UM


def _share_to_left(x_um):
    """Part of a steady current that leaves through the left strip: the layer
    runs from the inner edge of the left strip, 50 um, to that of the right
    one, 150 um, and each strip ends on its 50 Ohm load."""
    left_ohm = _layer_ohm(x_um - 50) + 50.0
    right_ohm = _layer_ohm(150 - x_um) + 50.0
    return right_ohm / (left_ohm + right_ohm)


def test_charge_between_two_strips_is_shared_by_the_distances_to_them():
    my_d = _device(sheet_resistance=1000.0)
    points = [60.0, 75.0, 80.0, 120.0, 140.0]

    with pwl_sources(dense=True):
        charges = _charges(_response(my_d, points))

    for x_um, (to_left, to_right) in zip(points, charges):
        assert to_left == pytest.approx(_share_to_left(x_um), rel=0.01)
        assert to_right == pytest.approx(1 - _share_to_left(x_um), rel=0.01)


def test_charge_shared_is_the_same_for_rc_nodes_of_half_the_width():
    # the same coordinates, the same strips at 20 to 50 um and 150 to 180 um,
    # on RC nodes of 10 um and of 5 um
    points = [75.0, 120.0]

    coarse = _charges(_response(_device(sheet_resistance=1000.0), points))
    fine = _charges(_response(_half_rc_nodes(sheet_resistance=1000.0), points))

    assert fine == pytest.approx(coarse, rel=0.01)


def test_response_of_a_point_mirrored_across_the_device_swaps_the_strips():
    # the strips and the load are symmetric about x = 100 um = l_x / 2
    my_d = _device(sheet_resistance=1000.0)

    near, mirrored = _response(my_d, [70.0, 130.0])

    np.testing.assert_allclose(
        near,
        mirrored[::-1],
        rtol=1e-3,
        atol=1e-4 * np.abs(near).max(),
    )


def test_strips_on_a_dielectric_over_a_grounded_layer_see_no_net_charge():
    # the layer held on ground at the RC node 19, the strips over 0.5 um of
    # oxide: the charge leaves through the ground and the strips see it pass
    my_d = _device(
        sheet_resistance=1000.0,
        grounded={"ring": [19, 19]},
        coupling={"thickness": 0.5, "permittivity": 3.9},
    )

    (waves,) = _response(my_d, [85.0])

    for wave in waves:
        assert np.abs(wave).max() > 0
        assert abs(wave.sum()) < 0.02 * np.abs(wave).sum()


def test_higher_sheet_resistance_keeps_more_of_the_signal_on_the_nearer_strip():
    # the wide strips of HPK in table 1 of arXiv:2407.09928: 500 um pitch,
    # 50 um of metal, 10 mm long, 50 um thick, 600 pF/mm^2 under the strips,
    # the layer of 400 or of 1600 Ohm a square. RC nodes of 50 um, 1.036 pF
    # each over 50 um of silicon; seven strips, the layer on ground at both
    # ends. A point 100 um from the middle of the strip s3, towards s4: the
    # more resistive the layer, the more of the amplitude stays on s3
    fractions = {}
    for ohm in (400.0, 1600.0):
        my_d = _build(
            {
                "read_ele_num": 70,
                "p_x": 50,
                "l_x": 3500,
                "l_y": 10000,
                "capacitance_pF": 1.036,
            },
            {
                "sheet_resistance": ohm,
                "grounded": {"near": [0, 0], "far": [69, 69]},
                "coupling": {"thickness": 0.0576, "permittivity": 3.9},
            },
            strips={f"s{k}": [10 * k + 5, 10 * k + 5] for k in range(7)},
        )
        (waves,) = _response(my_d, [1875.0])
        amplitude = np.abs(waves).max(axis=-1)
        fractions[ohm] = amplitude[3] / (amplitude[3] + amplitude[4])

    assert fractions[1600.0] > fractions[400.0] + 0.02
    assert fractions[400.0] > 0.5


@pytest.mark.parametrize("x_um", [201.0, -1.0])
def test_point_off_the_rc_nodes_of_the_layer_is_refused(x_um):
    my_d = _device(sheet_resistance=1000.0)

    with pytest.raises(ValueError, match="RC nodes of the layer"):
        shares(my_d, [x_um])


def _strip_admittance(frequencies_hz, **layer):
    my_d = _device(sheet_resistance=1000.0, **layer)
    rc_nodes = electrode_names(my_d.read_out_contact, my_d.read_ele_num)
    circuit, _ = device_row(my_d, rc_nodes)
    return admittance(circuit, frequencies_hz)


@pytest.mark.parametrize(
    "settings", ["", "set wr_singlescale", "set wr_singlescale\nset wr_vecnames"]
)
def test_admittance_between_two_read_outs_joined_by_one_kiloohm_is_a_conductance(
    tmp_path, monkeypatch, settings
):
    # a resistor of 1 kOhm between the two ports: 1 / 1000 Ohm = 1 mS on the
    # diagonal, minus that off it, and no imaginary part
    circuit = DeviceCircuit(
        lines=("R1 a b 1000",), sources={}, outputs={"a": "a", "b": "b"}
    )

    (tmp_path / ".spiceinit").write_text(settings + "\n")
    monkeypatch.setattr("raser.core.readout.linear_mna.assemble", lambda *a, **kw: None)
    monkeypatch.chdir(tmp_path)
    # Include a rounding tie at the ninth significant digit of wrdata.
    y = admittance(circuit, [1e3, 1234.567895, 1e6, 1e9, 1234567894.56])

    assert y.shape == (5, 2, 2)
    expected = np.array([[1e-3, -1e-3], [-1e-3, 1e-3]])
    for row in y:
        assert row.real == pytest.approx(expected, rel=1e-6, abs=1e-12)
        assert row.imag == pytest.approx(0.0, abs=1e-12)


def test_admittance_near_a_rounding_tie_keeps_the_resistor_conductance():
    circuit = DeviceCircuit(lines=("R1 a 0 1000",), sources={}, outputs={"a": "a"})
    # ngspice 46 prints 9.01270196 for 9.012701965000002 Hz.
    tie = 9.012701965
    frequencies = tie + np.arange(-4, 5) * np.spacing(tie)

    y = admittance(circuit, frequencies)

    np.testing.assert_allclose(y[:, 0, 0], 1e-3, rtol=1e-12)


def test_admittance_of_a_read_out_on_one_picofarad_is_its_susceptance():
    # j * 2 pi f C with C = 1 pF
    circuit = DeviceCircuit(lines=("C1 a 0 1p",), sources={}, outputs={"a": "a"})
    frequencies = np.array([1e6, 1e8])

    y = admittance(circuit, frequencies)

    expected = 2j * np.pi * frequencies * 1e-12
    assert y[:, 0, 0].imag == pytest.approx(expected.imag, rel=1e-6)
    assert y[:, 0, 0].real == pytest.approx(0.0, abs=1e-12)


def test_admittance_of_two_strips_on_an_open_layer_is_the_layer_between_them():
    # the strips touch the layer, which has no other way to ground: what goes
    # in at one strip comes out at the other, through the layer between their
    # inner edges at 50 and 150 um: 1000 Ohm a square * 100 um / 1000 um
    # = 100 Ohm, so -1 / 100 Ohm = -0.01 S off the diagonal
    (y,) = _strip_admittance([1e3])

    assert np.abs(y.sum(axis=1)).max() < 1e-3 * abs(y[0, 0])
    assert y[0, 1] == pytest.approx(y[1, 0], rel=1e-6)
    assert y[0, 1].real == pytest.approx(-1 / 100.0, rel=1e-2)


def test_admittance_of_strips_coupled_through_a_dielectric_has_no_direct_current():
    # the layer is held on ground at the RC node 19 and the strips lie on it
    # over 0.5 um of oxide: only the coupling capacitance carries current, and
    # its susceptance grows with the frequency
    y = _strip_admittance(
        [1e3, 1e9],
        grounded={"ring": [19, 19]},
        coupling={"thickness": 0.5, "permittivity": 3.9},
    )

    assert abs(y[0, 0, 0]) < 1e-3 * abs(y[1, 0, 0])


@pytest.mark.parametrize(
    "table",
    [
        [[9e3, -1e-3, 0, 1e-3, 0]],
        [[9e3, -1e-3, 0, 9e3, 1e-3, 0]] * 2,
        [[9e3, -1e-3, 0, 9e3, 1e-3, np.nan]],
        [[9e3, -1e-3, 0, 9000.00004, 1e-3, 0]],
        [[9000.00004, -1e-3, 0, 9000.00004, 1e-3, 0]],
    ],
)
def test_admittance_refuses_an_invalid_port_table(monkeypatch, table):
    circuit = DeviceCircuit(
        lines=("R1 a b 1000",), sources={}, outputs={"a": "a", "b": "b"}
    )
    monkeypatch.setattr("raser.core.readout.linear_mna.assemble", lambda *a, **kw: None)
    monkeypatch.setattr(np, "loadtxt", lambda *args, **kwargs: np.array(table))
    with pytest.raises(RuntimeError, match="ngspice"):
        admittance(circuit, [9e3])


@pytest.mark.parametrize("frequencies", [[], [0.0], [2e6, 1e6], [np.nan], [np.inf]])
def test_admittance_refuses_invalid_frequencies(frequencies):
    circuit = DeviceCircuit(lines=("R1 a 0 50",), sources={}, outputs={"a": "a"})

    with pytest.raises(ValueError):
        admittance(circuit, frequencies)
