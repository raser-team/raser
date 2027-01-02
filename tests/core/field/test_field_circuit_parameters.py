import json

import numpy as np
import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.field.assets import field_pickle_path
from raser.core.field.circuit_parameters import between_ports
from raser.core.field.circuit_parameters import device_circuit
from raser.core.field.circuit_parameters import field_circuit
from raser.core.field.circuit_parameters import junction_capacitance
from raser.core.field.circuit_parameters import part_of_row
from raser.core.field.circuit_parameters import weighting_capacitance
from raser.core.readout.spice import solve


def _device(**keys):
    content = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    return Detector("HPK-Si-PiN", {**content, **keys})


@pytest.mark.parametrize(
    "name, relative, area_m2, thickness_m",
    [
        ("HPK-Si-PiN", 11.9, 1.3e-3**2, 50e-6),
        ("HPK-Si-LGAD", 11.9, 1.3e-3**2, 50e-6),
        ("NJU-PiN", 9.76, 5e-3**2, 100e-6),
    ],
)
def test_library_planar_capacitance_follows_field_then_geometry(
    name, relative, area_m2, thickness_m
):
    device = Detector(name)
    estimate, source = junction_capacitance(device)
    assert source == "parallel plate"
    expected = 8.8541878128e-12 * relative * area_m2 / thickness_m
    assert estimate == pytest.approx(expected, rel=1e-12, abs=0)
    assert junction_capacitance(device, 3.9e-12) == (3.9e-12, "field")


def test_junction_capacitance_is_the_measured_one_before_any_other():
    farad, source = junction_capacitance(_device(capacitance_pF=4.2), 3.9e-12)

    assert farad == pytest.approx(4.2e-12, abs=0)
    assert source == "device file"


def test_junction_capacitance_of_the_field_where_none_is_measured():
    assert junction_capacitance(_device(), 3.9e-12) == (3.9e-12, "field")


def test_junction_capacitance_of_the_parallel_plate_where_there_is_no_other():
    # 11.9 x 8.854e-12 F/m x (1.3 mm)^2 / 50 um, the permittivity of silicon in its material file
    farad, source = junction_capacitance(_device())

    assert farad == pytest.approx(3.5613e-12, rel=1e-4, abs=0)
    assert source == "parallel plate"


def test_scipp_pixel_without_a_field_estimates_the_capacitance_of_one_pitch():
    device = Detector("SCIPP-DJ-LGAD-3x3-pixel")
    farad, source = junction_capacitance(device)

    # A 20 x 20 um pixel on 50 um silicon, before a weighting field is available.
    assert source == "parallel plate"
    assert farad == pytest.approx(8.43e-16, rel=1e-3, abs=0)


@pytest.mark.ngspice
def test_sensor_of_a_device_has_its_junction_capacitance_on_every_electrode():
    # 20 pF on a 50 Ohm load: each electrode answers its step with 1 ns
    wire = {
        "ports": {"in": "a", "out": "b"},
        "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
    }
    load = {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 50.0}},
    }
    dt_s = 20e-12
    times = -1e-9 + (np.arange(500) + 0.5) * dt_s
    step = np.where(times > 0, 1e-6, 0.0)

    circuit, values = device_circuit(_device(capacitance_pF=20.0), ["left", "right"])
    voltage = solve(
        {"stages": {"wire": wire}, "load": load},
        ["left", "right"],
        dt_s,
        [step, -2 * step],
        circuit,
    )

    assert values == {
        "junction_capacitance": {
            "farad": {
                "left": pytest.approx(20e-12, abs=0),
                "right": pytest.approx(20e-12, abs=0),
            },
            "from": "device file",
        },
        "between_electrodes": None,
        "bias_resistance": None,
        "coupling_capacitance": None,
        "metal_resistance": None,
        "between_ports": None,
        "undepleted_layer": None,
    }
    expected = 1e-6 * 50.0 * (1 - np.exp(-np.clip(times, 0, None) / 1e-9))
    off_the_jump = (times < 0) | (times > dt_s)
    assert voltage[0][off_the_jump] == pytest.approx(expected[off_the_jump], abs=2e-7)
    assert voltage[1][off_the_jump] == pytest.approx(
        -2 * expected[off_the_jump], abs=4e-7
    )


@pytest.mark.ngspice
def test_charge_through_the_coupling_capacitance_is_what_the_bias_resistance_leaves():
    # 1 uA for good on 20 pF: the electrode ends at 1 uA x 200 Ohm, and the
    # 30 pF to the read-out has taken 30 pF x 200 uV through the 50 Ohm load
    wire = {
        "ports": {"in": "a", "out": "b"},
        "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
    }
    load = {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 50.0}},
    }
    dt_s = 20e-12
    times = -1e-9 + (np.arange(5000) + 0.5) * dt_s
    step = np.where(times > 0, 1e-6, 0.0)

    circuit, values = device_circuit(
        _device(
            capacitance_pF=20.0, bias_resistance_ohm=200.0, coupling_capacitance_pF=30.0
        ),
        ["pad"],
    )
    voltage = solve(
        {"stages": {"wire": wire}, "load": load}, ["pad"], dt_s, [step], circuit
    )

    assert values["bias_resistance"] == {"ohm": 200.0}
    assert values["coupling_capacitance"] == {
        "farad": pytest.approx(30e-12, abs=0),
        "from": "device file",
    }
    assert voltage[0].sum() * dt_s == pytest.approx(
        50.0 * 30e-12 * 1e-6 * 200.0, rel=2e-3, abs=0
    )
    assert abs(voltage[0][-1]) < 1e-7


@pytest.mark.ngspice
def test_charge_on_a_device_not_fully_depleted_is_held_back_by_its_undepleted_layer():
    # 1 nC at once across 20 pF, behind it 2 kOhm and 60 pF, read out on
    # 1 Ohm: 60 / 80 of it is out at once, and the 20 / 80 left on the
    # undepleted layer comes with 2 kOhm x 80 pF = 160 ns
    wire = {
        "ports": {"in": "a", "out": "b"},
        "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
    }
    load = {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 1.0}},
    }
    dt_s = 1e-9
    times = (np.arange(1000) + 0.5) * dt_s
    current = np.zeros(1000)
    current[0] = 1e-9 / dt_s
    chain = {"stages": {"wire": wire}, "load": load}

    from_file, values = device_circuit(
        _device(
            capacitance_pF=20.0,
            undepleted_resistance_ohm=2e3,
            undepleted_capacitance_pF=60.0,
        ),
        ["pad"],
        solved_undepleted=(9e3, 9e-12),
    )
    from_field, of_field = device_circuit(
        _device(capacitance_pF=20.0), ["pad"], solved_undepleted=(2e3, 60e-12)
    )
    voltage = solve(chain, ["pad"], dt_s, [current], from_file)[0]

    assert values["undepleted_layer"] == {
        "ohm": 2e3,
        "farad": pytest.approx(60e-12, abs=0),
        "from": "device file",
    }
    assert of_field["undepleted_layer"] == {
        "ohm": 2e3,
        "farad": 60e-12,
        "from": "field",
    }
    assert from_field.lines == from_file.lines
    late = times > 5e-9
    # the exact voltage of this netlist on the 1 Ohm load: the pad and the
    # undepleted node, the 1 ns of current between them; once the 15 ps of the
    # load have passed it is the 20 / 80 left behind, coming with 160 ns
    # (1 - dt / (2 * 160 ns) of the 1 / 80 of 1 nC a nanosecond, as the current
    # takes 1 ns to come in)
    capacitance = np.array([[20e-12, -20e-12], [-20e-12, 80e-12]])
    conductance = np.diag([1 / (1.0 + 1e-6), 1 / 2e3])
    rate = -np.linalg.solve(capacitance, conductance)
    drive = np.linalg.solve(capacitance, np.array([1.0, -1.0])) * 1e-9 / dt_s
    values, vectors = np.linalg.eig(rate)
    # after the 1 ns of current, in the eigenbasis of the netlist
    at_dt = np.linalg.solve(vectors, np.linalg.solve(rate, drive))
    at_dt = (np.exp(values * dt_s) - 1) * at_dt
    modes = np.exp(np.outer(values, times[late] - dt_s)) * (vectors[0] * at_dt)[:, None]
    expected = np.real(modes.sum(axis=0))
    assert voltage[late] == pytest.approx(expected, rel=2e-3, abs=0)
    assert voltage.sum() * dt_s == pytest.approx(1.0 * 1e-9, rel=1e-2)


def test_undepleted_layer_with_one_of_its_two_values_is_an_error():
    with pytest.raises(ValueError, match="alone"):
        device_circuit(_device(undepleted_resistance_ohm=2e3), ["pad"])


def test_electrodes_of_a_device_not_fully_depleted_share_its_undepleted_layer():
    # one undepleted layer of the whole device, 2 kOhm and 60 pF, behind the
    # depleted layers of both electrodes
    circuit, _ = device_circuit(
        _device(capacitance_pF=20.0), ["a", "b"], solved_undepleted=(2e3, 60e-12)
    )

    depleted = {line.split()[0]: line.split() for line in circuit.lines}
    assert depleted["Ca_depleted"][2] == "undepleted"
    assert depleted["Cb_depleted"][2] == "undepleted"
    layer = [line.split() for line in circuit.lines if line.split()[0] == "R_undepleted"]
    assert len(layer) == 1
    assert layer[0][1:3] == ["undepleted", "0"]
    assert float(layer[0][3]) == pytest.approx(2e3, rel=1e-9, abs=0)
    assert circuit.sources == {
        "a": ("undepleted", "a_pad"),
        "b": ("undepleted", "b_pad"),
    }


@pytest.mark.parametrize("bias", [{}, {"bias_resistance_ohm": 50.0}], ids=["no resistor", "bias resistor"])
@pytest.mark.parametrize(
    "temperature",
    [0, -10, float("nan"), True, None, "254"],
    ids=["zero", "negative", "nan", "true", "null", "string"],
)
def test_device_temperature_that_is_not_a_positive_number_is_refused(temperature, bias):
    with pytest.raises(ValueError, match="device temperature"):
        device_circuit(_device(temperature=temperature, **bias), ["top"])


def _strips(**keys):
    """ITk-Si-strip with strips 5 mm long."""
    content = json.loads(device_file("ITk-Si-strip").read_text(encoding="utf-8"))
    return Detector("ITk-Si-strip", {**content, "l_y": 5000, **keys})


# of a strip, per cm: 1 pF in all, 0.5 pF to the two nearest strips together,
# 0.125 pF to the two next ones, 0.05 pF to the third ones, which is not coupled
ROW = {
    "unit": "F/cm",
    "of": "top",
    "total": 1.0e-12,
    "to": {
        "neighbour1": 0.5e-12,
        "neighbour2": 0.125e-12,
        "neighbour3": 0.05e-12,
        "bot": 0.325e-12,
    },
    "neighbours_coupled": 2,
}


@pytest.mark.ngspice
def test_charge_on_one_strip_of_a_row_is_shared_by_the_capacitances_between_them():
    # nothing leads the charge away within the run: the strips come to the
    # voltages their capacitances give. Each strip is 0.5 cm long and has
    # 0.5 pF in all; two strips have 0.125 pF between them one place apart
    # and 0.03125 pF two places apart
    wire = {
        "ports": {"in": "a", "out": "b"},
        "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
    }
    open_end = {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 1e12}},
    }
    electrodes = ["top1", "top2", "top3", "top4"]
    dt_s = 20e-12
    currents = np.zeros((4, 200))
    currents[1, 10:60] = 1e-6  # 1 fC on the second strip

    circuit, values = device_circuit(_strips(), electrodes, row=ROW)
    voltage = solve(
        {"stages": {"wire": wire}, "load": open_end},
        electrodes,
        dt_s,
        currents,
        circuit,
    )

    assert values["junction_capacitance"] == {
        "farad": {name: pytest.approx(0.5e-12, abs=0) for name in electrodes},
        "from": "field",
    }
    assert values["between_electrodes"] == {
        "farad": [
            pytest.approx(0.125e-12, abs=0),
            pytest.approx(0.03125e-12, abs=0),
        ],
        "from": "field",
    }
    near, far = 0.125e-12, 0.03125e-12
    capacitances = np.array(
        [
            [0.5e-12, -near, -far, 0.0],
            [-near, 0.5e-12, -near, -far],
            [-far, -near, 0.5e-12, -near],
            [0.0, -far, -near, 0.5e-12],
        ]
    )
    expected = np.linalg.solve(capacitances, [0.0, 1e-15, 0.0, 0.0])
    assert voltage[:, -1] == pytest.approx(expected, rel=1e-3)


def _capacitance_f(circuit, node, other=None):
    """Capacitance [F] the lines of a circuit lay on `node`: to `other`, or to
    all other nodes."""
    return sum(
        float(line.split()[3])
        for line in circuit.lines
        if line.startswith("C")
        and node in line.split()[1:3]
        and (other is None or other in line.split()[1:3])
    )


@pytest.mark.parametrize(("hit", "strips"), [("top5", 3), ("top0", 2)])
def test_undepleted_layer_of_a_part_of_a_row_has_the_depleted_layers_of_the_whole_row(
    hit, strips
):
    # a row of 10, each strip 0.5 pF in all, 0.125 pF to a strip one place
    # away and 0.03125 pF to one two places away: 9 and 8 such pairs. The
    # undepleted layer has 60 pF of its own; the strips, in the part or left
    # out, are on virtual ground
    electrodes = [f"top{number}" for number in range(10)]
    circuit = part_of_row(
        _strips(), electrodes, [hit], 1, row=ROW, solved_undepleted=(2e3, 60e-12)
    )

    depleted_f = 10 * 0.5e-12 - 2 * (9 * 0.125e-12 + 8 * 0.03125e-12)
    assert len(circuit.sources) == strips
    assert _capacitance_f(circuit, "undepleted") == pytest.approx(
        60e-12 + depleted_f, rel=1e-9, abs=0
    )


def test_strip_of_a_part_of_a_row_has_its_capacitance_to_the_strips_left_out_on_ground():
    # top4 to top6 of a row of 10: top4 lacks top3 and top2, top5 lacks top3
    # and top7, both two places away; across its depleted layer each has what
    # a strip in the middle of the row has
    near, far = 0.125e-12, 0.03125e-12
    electrodes = [f"top{number}" for number in range(10)]
    circuit = part_of_row(
        _strips(), electrodes, ["top5"], 1, row=ROW, solved_undepleted=(2e3, 60e-12)
    )

    for strip, left_out_f in (("top4", near + far), ("top5", 2 * far), ("top6", near + far)):
        pad = f"{strip}_pad"
        assert _capacitance_f(circuit, pad, "0") == pytest.approx(left_out_f, rel=1e-9, abs=0)
        assert _capacitance_f(circuit, pad, "undepleted") == pytest.approx(
            0.5e-12 - 2 * (near + far), rel=1e-9, abs=0
        )
        assert _capacitance_f(circuit, pad) == pytest.approx(0.5e-12, rel=1e-9, abs=0)


def test_capacitances_of_a_row_are_not_taken_for_a_device_without_strips():
    with pytest.raises(ValueError, match="not a row of strips"):
        device_circuit(_device(), ["top"], row=ROW)


def test_strip_with_less_capacitance_in_all_than_to_the_other_strips_is_an_error():
    # 0.1 pF measured in all; the field gives 0.125 pF to the nearest strip
    with pytest.raises(ValueError, match="to the other strips"):
        device_circuit(_strips(capacitance_pF=0.1), ["top1", "top2"], row=ROW)
    # 0.2 pF in all: more than the 0.125 pF between the two strips of the
    # part, less than the 0.3125 pF of a strip in the middle of the row of 10
    with pytest.raises(ValueError, match="to the other strips"):
        part_of_row(
            _strips(capacitance_pF=0.2), [f"top{n}" for n in range(10)], ["top0"], 1, row=ROW
        )


def test_strips_of_a_row_have_the_bias_resistance_and_coupling_of_the_device():
    circuit, _ = device_circuit(
        _strips(bias_resistance_ohm=1.5e6, coupling_capacitance_pF=10.0),
        ["top1", "top2"],
        row=ROW,
    )

    # ITk-Si-strip is at 254 K, 46.15 K below the circuit
    assert any(line.startswith("Rtop2_bias top2_pad 0 1500000 dtemp=") for line in circuit.lines)
    assert "Ctop2_coupling top2_pad top2_port 1e-11" in circuit.lines
    assert "Ctop1_top2 top1_pad top2_pad" in " ".join(circuit.lines)
    assert circuit.outputs == {"top1": "top1_port", "top2": "top2_port"}


# ROW read out from metals, per cm: 10 pF from a metal to its own implant; of
# the 0.5 pF to the two nearest strips 0.05 pF from metal to metal and 0.075 pF
# from the metal to their implants
METAL_ROW = {
    **ROW,
    "metal": {
        "coupling": 10e-12,
        "to": {"neighbour1": 0.05e-12, "neighbour2": 0.01e-12, "bot": 0.02e-12},
        "to_implants": {"neighbour1": 0.075e-12, "neighbour2": 0.01e-12},
    },
}


def test_metals_of_a_row_are_nodes_of_their_own_and_keep_its_capacitance_in_all():
    electrodes = [f"top{number}" for number in range(10)]
    device = _strips(bias_resistance_ohm=1.5e6)
    length_cm = float(device.l_y) * 1e-4
    circuit, values = device_circuit(device, electrodes, row=METAL_ROW)
    one, _ = device_circuit(_strips(), electrodes, row=ROW)

    assert circuit.outputs["top5"] == "top5_port"
    assert circuit.sources["top5"] == ("0", "top5_pad")
    assert values["coupling_capacitance"] == {
        "farad": pytest.approx(10e-12 * length_cm, rel=1e-9),
        "from": "field",
    }
    assert _capacitance_f(circuit, "top5_port", "top6_port") == pytest.approx(
        0.025e-12 * length_cm, rel=1e-8, abs=0
    )
    assert _capacitance_f(circuit, "top5_port", "top6_pad") == pytest.approx(
        0.0375e-12 * length_cm, rel=1e-8, abs=0
    )
    # with a metal and its implant at one voltage the strips are those of ROW
    for strip, other in (
        ("top0", "top1"), ("top5", "top6"), ("top5", "top7"), ("top0", "0"), ("top5", "0"),
    ):  # fmt: skip
        there = ["0"] if other == "0" else [f"{other}_pad", f"{other}_port"]
        joined = sum(
            _capacitance_f(circuit, f"{strip}_{end}", node)
            for end in ("pad", "port")
            for node in there
        )
        assert joined == pytest.approx(
            _capacitance_f(one, f"{strip}_pad", there[0]), rel=1e-8, abs=0
        )


def test_metal_of_a_part_of_a_row_has_the_strips_left_out_on_ground():
    electrodes = [f"top{number}" for number in range(10)]
    device = _strips(bias_resistance_ohm=1.5e6)
    part = part_of_row(
        device, electrodes, ["top5"], 1, row=METAL_ROW, solved_undepleted=(2e3, 60e-12)
    )
    whole, _ = device_circuit(
        device, electrodes, row=METAL_ROW, solved_undepleted=(2e3, 60e-12)
    )

    for strip in ("top4", "top5", "top6"):
        for node in (f"{strip}_pad", f"{strip}_port"):
            assert _capacitance_f(part, node) == pytest.approx(
                _capacitance_f(whole, node), rel=1e-8, abs=0
            )
    assert _capacitance_f(part, "undepleted") == pytest.approx(
        _capacitance_f(whole, "undepleted"), rel=1e-8, abs=0
    )


@pytest.mark.parametrize(
    ("row", "total_pf"), [(ROW, 0.2), (ROW, 0.3125), (METAL_ROW, 0.32)]
)
def test_port_measurement_needs_positive_back_capacitance_in_the_long_row(
    row, total_pf
):
    # Two strips alone need 0.125 pF each for their mutual capacitance.
    # In the long row each strip needs 0.3125 pF plus 0.01 pF for separate metal.
    device = _strips(capacitance_pF=total_pf, bias_resistance_ohm=1.5e6)
    with pytest.raises(ValueError, match="implant.*back.*long row"):
        device_circuit(device, ["top1", "top2"], row=row)


def test_between_read_outs_is_the_joined_capacitance_without_bias_and_drops_with_it():
    # an ideal coupling and no bias resistance leave strips of one node: the
    # two next strips, and what goes to them through the floating ones
    near, far, back = 3e-12, 1e-12, 2e-12
    joined = between_ports([near, far], back, None, None, [], [], 0.0)
    split = between_ports(
        [near / 2, far / 2], back, None, 1e-6, [near / 6, far / 6], [near / 6, far / 6],
        back / 4 + 2 * (near + far) / 3,
    )  # fmt: skip
    assert joined > 2 * near
    assert split == pytest.approx(joined, rel=1e-4)
    # grounded implants keep the charge that would go on to the next metal
    grounded = between_ports(
        [near / 2, far / 2], back, 1.0, 1e-9, [near / 6, far / 6], [near / 6, far / 6],
        back / 4 + 2 * (near + far) / 3,
    )  # fmt: skip
    assert grounded == pytest.approx(2 * near / 6, rel=1e-3)


def test_metal_of_a_strip_puts_a_third_of_its_resistance_before_the_read_out():
    device = _strips(metal_resistance_ohm_per_cm=15.0)
    circuit, values = device_circuit(device, ["top1", "top2"], row=ROW)

    third = 15.0 * float(device.l_y) * 1e-4 / 3
    assert values["metal_resistance"] == {"ohm": pytest.approx(third)}
    assert circuit.outputs == {"top1": "top1_end", "top2": "top2_end"}
    (line,) = [line for line in circuit.lines if line.startswith("Rtop1_metal ")]
    _, first, second, ohm, at = line.split()
    assert (first, second) == ("top1_pad", "top1_end")
    assert float(ohm) == pytest.approx(third)
    assert at.startswith("dtemp=")
    with pytest.raises(ValueError, match="no strips for metal_resistance"):
        device_circuit(_device(metal_resistance_ohm_per_cm=15.0), ["pad"])


def test_field_gives_a_planar_device_its_undepleted_bulk_for_its_area(tmp_path):
    # 10 um of the 50 um left undepleted at 100 V: 9.4 Ohm cm^2 and 262 pF per
    # cm^2 of the field, on the 0.0169 cm^2 of HPK-Si-PiN
    device = _device(bias={"electrode": "top", "voltage": 100.0})
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "HPK-Si-PiN", "area_factor": 0.0169}},
                "solved": {"undepleted": [100.0]},
            }
        )
    )
    (tmp_path / "100.0V.undepleted.json").write_text(
        json.dumps(
            {
                "undepleted_width_um": 10.0,
                "specific_resistance_ohm_cm2": 9.4,
                "specific_capacitance_pF": 262.0,
            }
        )
    )

    row, solved_f, undepleted = field_circuit(tmp_path, device)

    assert row is None
    assert solved_f is None
    assert undepleted == (
        pytest.approx(9.4 / 0.0169, rel=1e-12),
        pytest.approx(262.0e-12 * 0.0169, rel=1e-12, abs=0),
    )


def test_a_paired_undepleted_layer_of_the_device_needs_no_bulk_of_the_field(tmp_path):
    # a field with a depth axis that stores no undepleted bulk, as a TCAD
    # import before its bulk was written: the pair of the device file is taken
    # without looking for it, one key alone is refused first, and without the
    # pair the error names both the solve and the pair
    (tmp_path / "node.json").write_text(
        json.dumps({"files": {"device": {"det_name": "HPK-Si-PiN"}}, "solved": {}})
    )
    paired = _device(
        bias={"electrode": "top", "voltage": 100.0},
        capacitance_pF=20.0,
        undepleted_resistance_ohm=2e3,
        undepleted_capacitance_pF=60.0,
    )
    assert field_circuit(tmp_path, paired)[2] is None
    _, values = device_circuit(paired, ["top"], None)
    assert values["undepleted_layer"] == {"ohm": 2e3, "farad": 60e-12, "from": "device file"}

    alone = _device(
        bias={"electrode": "top", "voltage": 100.0}, undepleted_resistance_ohm=2e3
    )
    with pytest.raises(ValueError, match="undepleted_resistance_ohm alone"):
        field_circuit(tmp_path, alone)
    with pytest.raises(
        FileNotFoundError,
        match="no undepleted bulk at 100.0 V.*undepleted_resistance_ohm and undepleted_capacitance_pF",
    ):
        field_circuit(tmp_path, _device(bias={"electrode": "top", "voltage": 100.0}))


def test_field_gives_a_row_of_strips_the_capacitances_it_stored(tmp_path):
    device = _strips()
    stored = field_pickle_path(
        tmp_path / "weightingfield" / "top", "Capacitance", device.voltage
    ).with_suffix(".json")

    with pytest.raises(FileNotFoundError, match="-wf.*imported from TCAD"):
        field_circuit(tmp_path, device)

    stored.parent.mkdir(parents=True)
    stored.write_text(json.dumps(ROW))
    # fully depleted at its bias of -500 V
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "ITk-Si-strip"}},
                "solved": {"undepleted": [-500.0]},
            }
        )
    )
    (tmp_path / "-500.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )
    row, solved_f, undepleted = field_circuit(tmp_path, device)

    assert row == ROW
    assert solved_f is None
    assert undepleted is None


def test_field_gives_a_row_on_a_resistive_layer_no_capacitances_between_strips(
    tmp_path,
):
    # the strips of a resistive layer are joined by the layer, not a stitched
    # strip row: field_circuit returns row=None and does not ask for inter-strip
    # capacitances
    device = _strips(
        read_ele_num=20,
        read_out_contact=[{"x_span": 0, "y_span": 0, "name": "node"}],
        resistive_layer={
            "sheet_resistance": 1000.0,
            "contact": "top",
            "strips": {"left": [2, 4]},
        },
    )
    bias_v = float(device.voltage)
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "ITk-Si-strip"}},
                "solved": {"undepleted": [bias_v]},
            }
        )
    )
    (tmp_path / f"{bias_v}V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )

    row, solved_f, _ = field_circuit(tmp_path, device)

    assert row is None
    assert solved_f is None


def test_field_gives_a_device_the_capacitance_of_its_weighting_field(tmp_path):
    # A 2D weighting capacitance of 6.961 pF/cm extruded over 0.4 cm.
    # Place a distinct CV value beside it to check which asset supplies readout.
    content = json.loads(device_file("Su2020-Diamond").read_text(encoding="utf-8"))
    device = Detector("Su2020-Diamond", content)
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "Su2020-Diamond", "area_factor": 0.4}},
                "solved": {
                    "undepleted": [200.0],
                    "capacitance": [200.0],
                    "weighting": [200.0],
                },
            }
        )
    )
    (tmp_path / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )
    (tmp_path / "200.0V.cv.json").write_text(
        json.dumps({"specific_capacitance_pF": 92.93, "area_factor": 0.4})
    )
    stored = field_pickle_path(
        tmp_path / "weightingfield" / "top", "Capacitance", 200.0
    ).with_suffix(".json")
    stored.parent.mkdir(parents=True)
    stored.write_text(
        json.dumps(
            {
                "unit": "F/cm",
                "of": "top",
                "total": 6.961e-12,
                "to": {"bot": 6.961e-12},
            }
        )
    )

    _, solved_f, _ = field_circuit(tmp_path, device)
    _, values = device_circuit(device, ["top"], solved_f)

    assert values["junction_capacitance"] == {
        "farad": {"top": pytest.approx(2.7844e-12, rel=1e-6, abs=0)},
        "from": "field",
    }


def _hpk_at_200_v(folder, **keys):
    """HPK-Si-PiN at 200 V, fully depleted, in a field that solved 200 pF per
    cm^2 of its mesh at that bias and stored 1 pF per cm^2 with its weighting
    field."""
    device = _device(bias={"electrode": "top", "voltage": 200.0}, **keys)
    (folder / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "HPK-Si-PiN", "area_factor": 0.0169}},
                "solved": {
                    "undepleted": [200.0],
                    "capacitance": [200.0],
                    "weighting": [200.0],
                },
            }
        )
    )
    (folder / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )
    (folder / "200.0V.cv.json").write_text(
        json.dumps({"specific_capacitance_pF": 200.0, "area_factor": 0.0169})
    )
    stored = field_pickle_path(
        folder / "weightingfield" / "top", "Capacitance", 200.0
    ).with_suffix(".json")
    stored.parent.mkdir(parents=True)
    stored.write_text(
        json.dumps({"unit": "F/cm^2", "of": "top", "total": 1.0e-12, "to": {}})
    )
    return device


def test_field_gives_a_device_on_a_resistive_layer_its_weighting_capacitance(
    tmp_path,
):
    # the weighting field of a resistive layer is solved on resistive_layer.contact
    # ("top"), even when read_out_contact lists the RC node name ("node"); the
    # device takes the 1 pF per cm^2 of the weighting field on its 0.0169 cm^2,
    # not the 200 pF per cm^2 of 200.0V.cv.json
    device = _hpk_at_200_v(
        tmp_path,
        read_out_contact=[{"x_span": 0, "y_span": 0, "name": "node"}],
        resistive_layer={"sheet_resistance": 630.0, "contact": "top"},
    )

    _, solved_f, _ = field_circuit(tmp_path, device)

    assert isinstance(solved_f, float)
    assert solved_f == pytest.approx(1.0e-12 * 0.0169, rel=1e-12, abs=0)


def test_resistive_layer_missing_weighting_capacitance_or_contact_is_an_error(tmp_path):
    # Once the weighting field is solved at 200 V, a missing Capacitance_200V.json
    # for resistive_layer.contact raises ValueError naming both -wf and -ext.
    device = _device(
        bias={"electrode": "top", "voltage": 200.0},
        read_out_contact=[{"x_span": 0, "y_span": 0, "name": "node"}],
        resistive_layer={"sheet_resistance": 630.0, "contact": "top"},
    )
    (tmp_path / "node.json").write_text(
        json.dumps({"solved": {"undepleted": [200.0], "weighting": [200.0]}})
    )
    (tmp_path / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )

    with pytest.raises(
        ValueError,
        match=r"200\.0 V.*Capacitance_200V\.json.*raser field HPK-Si-PiN -wf.*-ext",
    ):
        field_circuit(tmp_path, device)

    # A device file with capacitance_pF skips reading Capacitance_<V>V.json.
    measured = _device(
        capacitance_pF=4.2,
        bias={"electrode": "top", "voltage": 200.0},
        read_out_contact=[{"x_span": 0, "y_span": 0, "name": "node"}],
        resistive_layer={"sheet_resistance": 630.0, "contact": "top"},
    )
    _, solved_measured, _ = field_circuit(tmp_path, measured)
    assert solved_measured is None

    # Without capacitance_pF, a resistive layer missing resistive_layer.contact is refused.
    no_contact = _device(
        bias={"electrode": "top", "voltage": 200.0},
        read_out_contact=[{"x_span": 0, "y_span": 0, "name": "node"}],
        resistive_layer={"sheet_resistance": 630.0},
    )
    with pytest.raises(ValueError, match=r"resistive_layer\.contact"):
        weighting_capacitance(tmp_path, no_contact)


def test_field_gives_the_same_device_without_a_resistive_layer_its_weighting_capacitance(
    tmp_path,
):
    # 1 pF per cm^2 of the weighting field on the 0.0169 cm^2 of HPK-Si-PiN
    device = _hpk_at_200_v(tmp_path)

    _, solved_f, _ = field_circuit(tmp_path, device)

    assert solved_f == {"top": pytest.approx(1.0e-12 * 0.0169, rel=1e-12, abs=0)}


def test_field_gives_each_device_electrode_its_weighting_capacitance(tmp_path):
    # top1 and top2 have 1 and 3 pF per cm on the 0.0169 cm^2 area factor.
    device = _device(
        bias={"electrode": "top1", "voltage": 200.0},
        read_out_contact=[
            {"x_span": 0, "y_span": 0, "name": "top1"},
            {"x_span": 0, "y_span": 0, "name": "top2"},
        ],
    )
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": device.det_name, "area_factor": 0.0169}},
                "solved": {"undepleted": [200.0], "weighting": [200.0]},
            }
        )
    )
    for electrode, total in (("top1", 1.0e-12), ("top2", 3.0e-12)):
        stored = field_pickle_path(
            tmp_path / "weightingfield" / electrode, "Capacitance", 200.0
        ).with_suffix(".json")
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_text(
            json.dumps(
                {"unit": "F/cm^2", "of": electrode, "total": total, "to": {}}
            )
        )

    (tmp_path / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )

    _, solved_f, _ = field_circuit(tmp_path, device)
    circuit, values = device_circuit(device, ["top1", "top2"], solved_f)

    assert values["junction_capacitance"] == {
        "farad": {
            "top1": pytest.approx(1.0e-12 * 0.0169, abs=0),
            "top2": pytest.approx(3.0e-12 * 0.0169, abs=0),
        },
        "from": "field",
    }
    assert circuit.alike == (("top1",), ("top2",))


def test_missing_weighting_capacitance_after_solving_is_an_error(tmp_path):
    # Deliberate error: a solved non-TCAD field has no top2 capacitance file.
    device = _device(
        bias={"electrode": "top1", "voltage": 200.0},
        read_out_contact=[
            {"x_span": 0, "y_span": 0, "name": "top1"},
            {"x_span": 0, "y_span": 0, "name": "top2"},
        ],
    )
    (tmp_path / "node.json").write_text(
        json.dumps({"solved": {"undepleted": [200.0], "weighting": [200.0]}})
    )
    (tmp_path / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )

    with pytest.raises(
        ValueError,
        match=r"200\.0 V.*Capacitance_200V\.json.*raser field HPK-Si-PiN -wf.*raser field HPK-Si-PiN -ext",
    ):
        field_circuit(tmp_path, device)


def test_device_file_capacitance_ignores_missing_weighting_capacitance(tmp_path):
    device = _device(
        capacitance_pF=4.2,
        bias={"electrode": "top", "voltage": 200.0},
    )
    (tmp_path / "node.json").write_text(
        json.dumps({"solved": {"undepleted": [200.0], "weighting": [200.0]}})
    )
    (tmp_path / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )

    _, solved_f, _ = field_circuit(tmp_path, device)
    _, values = device_circuit(device, ["top"], solved_f)

    assert values["junction_capacitance"] == {
        "farad": {"top": pytest.approx(4.2e-12, abs=0)},
        "from": "device file",
    }


def test_missing_imported_weighting_capacitance_after_solving_is_an_error(tmp_path):
    # Deliberate error: converted.devsim no longer exempts a solved weighting node
    # from missing Capacitance_<V>V.json; both -wf and -ext commands are named.
    device = _device(bias={"electrode": "top", "voltage": 200.0})
    (tmp_path / "node.json").write_text(
        json.dumps({"solved": {"weighting": [200.0]}})
    )
    (tmp_path / "converted.devsim").touch()

    with pytest.raises(
        ValueError,
        match=r"200\.0 V.*Capacitance_200V\.json.*raser field HPK-Si-PiN -wf.*raser field HPK-Si-PiN -ext",
    ):
        weighting_capacitance(tmp_path, device)


def test_imported_field_node_with_capacitance_json_supplies_field_capacitance(tmp_path):
    # A 2D TCAD-imported multi-strip node (like X1, with converted.devsim) whose
    # import wrote Capacitance_<V>V.json supplies each electrode's field
    # capacitance (~1.05 pF/cm * 2.41 cm) instead of the parallel-plate estimate.
    device = _strips(
        bias={"electrode": "bot", "voltage": -200.0},
        l_z=150.0,
        l_y=24100.0,
        area_factor=2.41,
        read_ele_num=2,
        read_out_contact=[
            {"x_span": 0, "y_span": 0, "name": "top1"},
            {"x_span": 0, "y_span": 0, "name": "top2"},
        ],
    )
    (tmp_path / "node.json").write_text(
        json.dumps({"solved": {"weighting": [-200.0]}})
    )
    (tmp_path / "converted.devsim").touch()
    for electrode, total in (("top1", 1.05e-12), ("top2", 1.08e-12)):
        stored = field_pickle_path(
            tmp_path / "weightingfield" / electrode, "Capacitance", -200.0
        ).with_suffix(".json")
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_text(
            json.dumps(
                {
                    "unit": "F/cm",
                    "of": electrode,
                    "total": total,
                    "to": {"bot": 0.50e-12, "other": total - 0.50e-12},
                }
            )
        )

    solved_f = weighting_capacitance(tmp_path, device)
    _, values = device_circuit(device, ["top1", "top2"], solved_f)

    assert values["junction_capacitance"] == {
        "farad": {
            "top1": pytest.approx(1.05e-12 * 2.41, rel=1e-12, abs=0),
            "top2": pytest.approx(1.08e-12 * 2.41, rel=1e-12, abs=0),
        },
        "from": "field",
    }

    # A repeated single-contact strip row whose Capacitance_<V>V.json lacks
    # neighbours_coupled (as from a TCAD import) raises ValueError, not KeyError.
    row_folder = tmp_path / "row_tcad"
    row_device = _strips()
    stored_row = field_pickle_path(
        row_folder / "weightingfield" / "top", "Capacitance", row_device.voltage
    ).with_suffix(".json")
    stored_row.parent.mkdir(parents=True)
    stored_row.write_text(
        json.dumps({"unit": "F/cm", "of": "top", "total": 1.0e-12, "to": {"bot": 1.0e-12}})
    )
    with pytest.raises(ValueError, match=r"neighbours_coupled.*-wf"):
        field_circuit(row_folder, row_device)


def test_pixel_with_one_contact_reuses_its_weighting_capacitance(tmp_path):
    # Deliberate error: indexing the weighting dict by top1 would raise KeyError.
    content = json.loads(device_file("TAICHU3").read_text(encoding="utf-8"))
    content.update({"x_ele_num": 2, "y_ele_num": 2, "area_factor": 0.25})
    device = Detector("TAICHU3", content)
    stored = field_pickle_path(
        tmp_path / "weightingfield" / "top", "Capacitance", device.voltage
    ).with_suffix(".json")
    stored.parent.mkdir(parents=True)
    stored.write_text(json.dumps({"unit": "F", "of": "top", "total": 2.0e-12}))

    solved_f = weighting_capacitance(tmp_path, device)
    _, values = device_circuit(
        device, [f"top{number}" for number in range(1, 5)], solved_f
    )

    assert values["junction_capacitance"]["farad"] == {
        f"top{number}": pytest.approx(2.0e-12 * 0.25, abs=0)
        for number in range(1, 5)
    }


def test_weighting_capacitance_in_the_unit_of_another_mesh_is_an_error(tmp_path):
    # a two-dimensional mesh of Su2020-Diamond has its capacitance per cm
    content = json.loads(device_file("Su2020-Diamond").read_text(encoding="utf-8"))
    device = Detector("Su2020-Diamond", content)
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "Su2020-Diamond", "area_factor": 0.4}},
                "solved": {"undepleted": [200.0], "weighting": [200.0]},
            }
        )
    )
    (tmp_path / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )
    stored = field_pickle_path(
        tmp_path / "weightingfield" / "top", "Capacitance", 200.0
    ).with_suffix(".json")
    stored.parent.mkdir(parents=True)
    stored.write_text(
        json.dumps({"unit": "F/cm^2", "of": "top", "total": 6.961e-12, "to": {}})
    )

    with pytest.raises(ValueError, match=r"in F/cm\^2; .* has it in F/cm$"):
        field_circuit(tmp_path, device)
