"""Electrical checks on independent grids and on the metal surrounding a window."""

import json
import re

import numpy as np
import pytest
from scipy.sparse.linalg import eigsh
from scipy.special import jn_zeros

from raser.core.device.build_device import Detector
from raser.core.device.geometry import channel_names, current_channels, outside_opening
from raser.core.field.assets import field_pickle_path
from raser.core.field.circuit_parameters import (
    device_circuit,
    field_circuit,
    part_of_row,
)
from raser.core.field.device_circuit import side_by_side
from raser.core.field.resistive_layer import electrode_grid, shares
from raser.core.readout.linear_mna import assemble


def test_two_pixels_have_separate_sheets_and_one_output_each():
    pixels = [
        electrode_grid(name, (5, 5), (100, 50), (0, 0, 0, 4), 1000, 2e-12, "0", 300)
        for name in ("left", "right")
    ]
    pair = side_by_side(pixels)
    assert len(pair.sources) == 50
    assert list(pair.outputs) == ["left", "right"]
    nodes = [{node for _, node in pixel.sources.values()} for pixel in pixels]
    assert not nodes[0].intersection(nodes[1])
    for name, pixel in zip(pair.outputs, pixels, strict=True):
        assert sum(b == pair.outputs[name] for a, b in pixel.sources.values()) == 5
        elements = [line.split() for line in pixel.lines]
        total = sum(float(v[3]) for v in elements if v[0].startswith("C"))
        assert total == pytest.approx(2e-12, abs=1e-25)
        # 20 by 10 um cells, half a cell to the metal, one between free centres.
        assert {float(v[3]) for v in elements if v[0].startswith("R")} == {
            500,
            1000,
            2000,
        }


def _disk_mode(n):
    # Unit square in mm, uniform capacitance density and a shorted contact.
    size = (1000, 1000)
    grid = (n, n)
    contact = outside_opening(grid, size, 450)
    sheet = electrode_grid("top", grid, size, contact, 1000, 1e-12, "0", 300)
    model = assemble(sheet.lines, list(sheet.outputs.values()), ports=True)
    interior = [
        index for name, index in model.nodes.items() if name.startswith("layer_")
    ]
    g = model.g[interior, :][:, interior]
    c = model.c[interior, :][:, interior]
    rate = eigsh(
        g, M=c, k=1, sigma=0, v0=np.ones(len(interior)), return_eigenvectors=False
    )[0]
    return 1 / rate


def test_disk_relaxation_approaches_the_first_dirichlet_mode():
    exact = 1000 * 1e-12 * 0.45**2 / jn_zeros(0, 1)[0] ** 2
    coarse, fine = _disk_mode(9), _disk_mode(41)
    assert abs(fine - exact) < abs(coarse - exact)


def test_opening_must_fit_and_have_a_contact():
    with pytest.raises(ValueError, match="radius"):
        outside_opening((9, 9), (200, 100), 51)
    with pytest.raises(ValueError, match="resolve"):
        outside_opening((2, 2), (100, 100), 50)
    for n, radius in ((2, 50), (4, 10)):
        with pytest.raises(ValueError, match="resolve"):
            _pad(
                {"grid": [n, n], "opening_radius_um": radius, "sheet_resistance": 1000},
                l_x=100,
                l_y=100,
            )


# Synthetic dimensions and circuit values for electrical checks only.
STRIP = {
    "segments": 4,
    "y_um": [[500, 10500]],
    "bias_end": "low",
    "readout_end": "high",
    "implant_resistance_ohm_per_cm": 4000,
}
ROW = {
    "unit": "F/cm",
    "total": 2e-12,
    "to": {"neighbour1": 1e-12},
    "neighbours_coupled": 1,
    "metal": {
        "coupling": 10e-12,
        "to": {"neighbour1": 0.1e-12, "bot": 0.02e-12},
        "to_implants": {"neighbour1": 0.2e-12},
    },
}


def _strips(rc=STRIP, **settings):
    data = {
        **Detector("ITk-Si-strip").device_dict,
        "l_y": 11000,
        "read_ele_num": 5,
        "metal_resistance_ohm_per_cm": 20,
        "bias_resistance_ohm": 1e6,
        **settings,
    }
    if rc is not None:
        data["electrode_rc"] = rc
    return Detector("ITk-Si-strip", data)


def _pad(rc, **settings):
    return Detector(
        "NJU-PiN", {**Detector("NJU-PiN").device_dict, "electrode_rc": rc, **settings}
    )


def test_direct_row_has_one_conductor_per_strip_and_preserves_partial_rows():
    rc = {
        "segments": 4,
        "y_um": [[500, 10500]],
        "readout_end": "high",
        "bias_end": "low",
    }
    device = _strips(rc)
    names = channel_names(device)
    row = {k: v for k, v in ROW.items() if k != "metal"}
    whole, values = device_circuit(
        device, names, row=row, solved_undepleted=(100, 1e-12)
    )
    assert values["coupling_capacitance"] is None
    assert values["metal_resistance"] is None
    assert list(whole.sources) == current_channels(device)
    assert whole.outputs == {e: f"{e}_rc4_pad" for e in names}
    assert {a for a, _ in whole.sources.values()} == {"undepleted"}
    assert all("_port" not in line for line in whole.lines)
    lines = [line.split() for line in whole.lines]
    assert [float(v[3]) for v in lines if v[0].endswith("_line")] == [5] * 20
    assert [v[1] for v in lines if v[0].endswith("_bias")] == [
        f"{e}_rc0_pad" for e in names
    ]
    assert "Ctop2_rc2_top3_rc2 top2_rc2_pad top3_rc2_pad 1.25e-13" in whole.lines
    local = part_of_row(
        device, names, ["top3_rc2"], 1, row=row, solved_undepleted=(100, 1e-12)
    )
    assert list(local.outputs) == names[1:4]
    assert "Ctop2_rc2_left_out top2_rc2_pad 0 1.25e-13" in local.lines
    assert sum(line.startswith("C_undepleted_rest ") for line in local.lines) == 1


def test_a_separate_readout_metal_cannot_become_a_direct_contact_by_omission():
    rc = {"segments": 1, "y_um": [[500, 10500]], "readout_end": "low"}
    with pytest.raises(ValueError, match="bias_end"):
        _strips(rc)
    with pytest.raises(ValueError, match="bias_resistance"):
        _strips(dict(rc, bias_end="high"), bias_resistance_ohm=None)
    with pytest.raises(ValueError, match="implant_resistance"):
        _strips(dict(rc, bias_end="high"), coupling_capacitance_pF=10)
    device = _strips(dict(rc, bias_end="high"))
    with pytest.raises(ValueError, match="implant_resistance"):
        device_circuit(device, channel_names(device), row=ROW)
    for metal in ({}, {"coupling": 0}, {"coupling": float("nan")}):
        with pytest.raises(ValueError, match="coupling_capacitance"):
            device_circuit(_strips(), channel_names(device), row=dict(ROW, metal=metal))
    with pytest.raises(ValueError, match="unknown key"):
        _strips(dict(rc, coupling="dc"), bias_resistance_ohm=None)


def test_each_segment_keeps_both_layers_and_the_undepleted_back():
    device = _strips()
    names = channel_names(device)
    whole, values = device_circuit(
        device, names, row=ROW, solved_undepleted=(100, 1e-12)
    )
    assert list(whole.sources) == current_channels(device)
    assert list(whole.outputs) == names
    assert whole.outputs["top3"] == "top3_rc4_port"
    assert {a for a, _ in whole.sources.values()} == {"undepleted"}
    assert values["metal_resistance"] is None
    assert values["coupling_capacitance"]["from"] == "field"
    assert values["junction_capacitance"]["farad"]["top3"] == 2e-12
    lines = [line.split() for line in whole.lines]
    assert [item[1] for item in lines if item[0].endswith("_bias")] == [
        f"{e}_rc0_pad" for e in names
    ]
    for rail, resistance in (("pad", 1000), ("port", 5)):
        assert [
            float(item[3]) for item in lines if item[0].endswith(f"_{rail}_line")
        ] == [resistance] * 20
    # Compare every capacitor to the unsplit row of the same active length.
    ref, _ = device_circuit(
        _strips(None, l_y=10000, metal_resistance_ohm_per_cm=None),
        names,
        row=ROW,
        solved_undepleted=(100, 1e-12),
    )

    def caps(lines):
        totals: dict[tuple[str, ...], float] = {}
        for line in lines:
            if line.startswith("C"):
                name, a, b, value = line.split()
                steps = re.findall(r"_rc(\d+)", name)
                assert len(set(steps)) <= 1
                pair = tuple(re.sub(r"_rc\d+", "", node) for node in (a, b))
                totals[pair] = totals.get(pair, 0) + float(value)
        return totals

    assert caps(whole.lines) == pytest.approx(caps(ref.lines), abs=1e-24)
    assert [
        float(item[3])
        for item in lines
        if item[0].startswith("Ctop3_") and item[0].endswith("_coupling")
    ] == pytest.approx([1.25e-12, 2.5e-12, 2.5e-12, 2.5e-12, 1.25e-12], abs=1e-24)
    local = part_of_row(
        device, names, ["top3_rc2"], 1, row=ROW, solved_undepleted=(100, 1e-12)
    )
    assert list(local.outputs) == names[1:4]
    assert list(local.sources) == current_channels(device)[5:20]
    assert any("_left_out" in item for item in local.lines)
    assert sum(item.startswith("C_undepleted_rest ") for item in local.lines) == 1


@pytest.mark.parametrize("names", [["top"], ["left", "right"]])
def test_transverse_capacitance_uses_the_same_length_as_line_resistance(
    tmp_path, names
):
    settings = dict(
        read_ele_num=len(names),
        read_out_contact=[{"name": name} for name in names],
        area_factor=4.8,
        coupling_capacitance_pF=10,
        undepleted_resistance_ohm=100,
        undepleted_capacitance_pF=1,
    )
    rc = dict(STRIP, segments=1, bias_end="high", readout_end="low")
    d = _strips(rc, **settings)
    for k, name in enumerate(names):
        stored = field_pickle_path(
            tmp_path / "weightingfield" / name, "Capacitance", d.voltage
        ).with_suffix(".json")
        stored.parent.mkdir(parents=True)
        stored.write_text(json.dumps({"unit": "F/cm", "total": (2 + k) * 1e-12}))
    row, caps, _ = field_circuit(tmp_path, d)
    assert row is None
    expected = {name: (2 + k) * 1e-12 for k, name in enumerate(names)}
    assert caps == pytest.approx(expected, abs=1e-25)
    circuit, _ = device_circuit(d, names, caps)
    for name in names:
        assert circuit.outputs[name] == f"{name}_rc0_port"
        assert any(line.startswith(f"R{name}_rc1_bias ") for line in circuit.lines)
        assert sum(
            float(line.split()[3])
            for line in circuit.lines
            if line.startswith(f"C{name}_rc") and "_depleted " in line
        ) == pytest.approx(expected[name], abs=1e-25)
    _, original, _ = field_circuit(tmp_path, _strips(None, **settings))
    assert original == pytest.approx(
        {k: 4.8 * v for k, v in expected.items()}, abs=1e-25
    )


def test_positions_resolve_within_one_conductor():
    strip = _strips()
    assert shares(strip, (strip.l_x / 2, 500)) == {10: 1.0}
    assert shares(strip, (strip.l_x / 2, 10500)) == {14: 1.0}
    assert shares(strip, (strip.l_x / 2, 2375)) == {10: 0.25, 11: 0.75}
    with pytest.raises(ValueError, match="No strip"):
        shares(strip, (strip.l_x / 2, 200))
    grid = _pad(
        {"grid": [5, 5], "contact": [0, 0, 0, 4], "sheet_resistance": 1000},
        electrodes="pixel",
        x_ele_num=2,
        y_ele_num=1,
        p_x=2500,
        p_y=5000,
    )
    assert shares(grid, (500, 1000)) == {0: 0.25, 1: 0.25, 5: 0.25, 6: 0.25}
    assert shares(grid, (1000, 1000)) == {5: 0.25, 6: 0.25, 10: 0.25, 11: 0.25}
    assert shares(grid, (5000, 5000)) == {49: 1.0}
    circuit, _ = device_circuit(grid, channel_names(grid), 2e-12)
    assert list(circuit.sources) == current_channels(grid)
    assert list(circuit.outputs) == channel_names(grid)
    assert len(circuit.sources) == 50 and len(circuit.outputs) == 2
    disk = _pad({"grid": [5, 5], "opening_radius_um": 2200, "sheet_resistance": 1000})
    single, _ = device_circuit(disk, channel_names(disk), 2e-12)
    assert len(single.sources) == 25 and len(single.outputs) == 1


@pytest.mark.parametrize(
    "over",
    [
        {"segments": True},
        {"segments": 0},
        {"bias_end": "left"},
        {"readout_end": None},
        {"y_um": [[1, 2], [4, 5]]},
        {"y_um": [[4, 3]]},
        {"y_um": [[0, 11001]]},
        {"implant_resistance_ohm_per_cm": float("inf")},
        {"contact": [0, 1, 1, 2]},
    ],
)
def test_bad_strip_parameters(over):
    with pytest.raises(ValueError, match="electrode_rc"):
        _strips({**STRIP, **over})


def test_missing_coupling_and_mixed_definitions_are_errors():
    strips = _strips()
    with pytest.raises(ValueError, match="coupling_capacitance"):
        device_circuit(strips, channel_names(strips), 1e-12)
    with pytest.raises(ValueError, match="metal_resistance"):
        _strips(metal_resistance_ohm_per_cm=None)
    with pytest.raises(ValueError, match="resistive_layer"):
        _strips(resistive_layer={"contact": "top"})
    rc = {"grid": [5, 5], "sheet_resistance": 1000, "contact": [0, 0, 0, 4]}
    for bad in (
        {},
        {**rc, "opening_radius_um": 200},
        {**rc, "sheet_resistance": 0},
        {**rc, "grid": [2.0, 4]},
        {**rc, "contact": [0, 0, 0, 5]},
    ):
        with pytest.raises(ValueError, match="electrode_rc"):
            _pad(bad)
