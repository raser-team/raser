"""An impulse, drift steps and the current file use the same positions."""

from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current.cal_current import CalCurrent
from raser.core.current.currents import (
    CurrentsWriter,
    EventCurrents,
    append_currents,
    read_currents,
)
from raser.core.device.build_device import Detector
from raser.core.device.geometry import channel_names, current_channels
from raser.core.field.circuit_parameters import device_circuit, part_of_row
from raser.core.field.resistive_layer import shares
from raser.core.readout.job import write_waveforms
from raser.core.readout.network import impulse_response, scan_points
from raser.core.readout.spice import solve
from raser.core.readout.waveforms import read_waveforms
from raser.core.reconstruction.pixel_clusters import table_from_charges

# Uniform sheets and strips on a resistive load, not calibrated device values.
LOAD = {
    "stages": {},
    "load": {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 50.0}},
    },
}
ROW = {
    "unit": "F/cm",
    "total": 2e-12,
    "to": {"neighbour1": 1e-12},
    "neighbours_coupled": 1,
}
DT = 1e-12


def strip(end="low", *, count=1, segments=8, bias="low"):
    data = {
        **Detector("ITk-Si-strip").device_dict,
        "l_y": 10000,
        "read_ele_num": count,
        "metal_resistance_ohm_per_cm": 100,
        "bias_resistance_ohm": 1e6,
        "coupling_capacitance_pF": 10,
        "electrode_rc": {
            "segments": segments,
            "y_um": [[0, 10000]],
            "implant_resistance_ohm_per_cm": 4000,
            "bias_end": bias,
            "readout_end": end,
        },
    }
    return Detector("ITk-Si-strip", data)


def sheet(pixels=False):
    data = {
        **Detector("NJU-PiN").device_dict,
        "l_x": 1000,
        "l_y": 1000,
        "capacitance_pF": 1,
        "electrode_rc": {
            "grid": [5, 5] if pixels else [21, 21],
            "sheet_resistance": 1000,
            "opening_radius_um": 220 if pixels else 450,
        },
    }
    if pixels:
        data.update(electrodes="pixel", x_ele_num=2, y_ele_num=1, p_x=500, p_y=1000)
    return Detector("NJU-PiN", data)


def test_same_strip_change_only_the_end_and_reverse_the_arrival_order():
    v = []
    for end in ("low", "high"):
        d = strip(end)
        circuit, _ = device_circuit(d, channel_names(d), row=ROW)
        points = scan_points(d)[[2, 4, 6]]
        np.testing.assert_array_equal(points[:, 1], [2500, 5000, 7500])
        v.append(impulse_response(d, circuit, LOAD, points, dt=DT, bins=1000)[:, 0, :])
    assert np.argmax(v[0][0]) < np.argmax(v[0][2])
    assert np.argmax(v[1][0]) > np.argmax(v[1][2])
    print(
        "strip peak samples (1 ps), low and high",
        [a.argmax(axis=1).tolist() for a in v],
    )


def test_direct_strip_reproduces_the_gadomski_line_centroid():
    # Same electrical data and test pulse as the separate T circuit in test_linear_mna.
    # This time the device builds the line, using 1 mm intervals and endpoint capacitors.
    data = dict(
        Detector("ITk-Si-strip").device_dict,
        read_ele_num=1,
        l_y=78000,
        metal_resistance_ohm_per_cm=100,
        capacitance_pF=12.48,
        electrode_rc={"segments": 78, "y_um": [[0, 78000]], "readout_end": "low"},
    )
    d = Detector("ITk-Si-strip", data)
    circuit, values = device_circuit(d, channel_names(d))
    assert values["coupling_capacitance"] is values["bias_resistance"] is None
    assert len(circuit.sources) == 79 and len(circuit.outputs) == 1
    dt = 10e-12
    t = np.arange(12001) * dt
    drive = np.interp(t, [0, 1e-9, 2e-9], [0, 1e-6, 0])

    def pulse(y):
        currents = np.zeros((len(circuit.sources), len(t)))
        for i, weight in shares(d, (d.l_x / 2, y)).items():
            currents[i] = weight * drive
        return solve(LOAD, current_channels(d), dt, currents, circuit)[0] / 50

    near, far = pulse(5000), pulse(78000)
    assert far.max() < near.max()
    assert far.argmax() > near.argmax()
    assert (far >= far.max() / 2).sum() > (near >= near.max() / 2).sum()
    np.testing.assert_allclose(
        [near.sum() * dt, far.sum() * dt], 1e-15, rtol=1e-6, atol=0
    )
    lag = np.average(t, weights=far) - np.average(t, weights=near)
    assert lag == pytest.approx(100 * 1.6e-12 * 7.3**2 / 2, rel=1e-6, abs=0)
    print(
        "DC device peaks (nA)",
        near.max() * 1e9,
        far.max() * 1e9,
        "centroid lag (ns)",
        lag * 1e9,
    )


def test_window_charge_reaches_one_metal_at_different_times():
    d = sheet()
    circuit, _ = device_circuit(d, channel_names(d))
    x = scan_points(d)[[10, 18]]
    traces = impulse_response(d, circuit, LOAD, x, dt=DT, bins=1200)[:, 0]
    assert np.argmax(traces[0]) > np.argmax(traces[1])
    assert traces[0].max() < traces[1].max()
    # Both traces reach the same 50 ohm termination.
    np.testing.assert_allclose(traces.sum(axis=1) * DT / 50, 1e-15, rtol=1e-5, atol=0)
    print(
        "pad peaks (mV)",
        traces.max(axis=1) * 1e3,
        "peak samples (1 ps)",
        traces.argmax(axis=1),
    )


def test_file_local_solve_matches_direct_injection(tmp_path):
    d = strip(count=9, segments=32)
    names = channel_names(d)
    circuit, values = device_circuit(d, names, row=ROW)
    sites = current_channels(d)
    assert (len(sites), len(names)) == (297, 9)
    point = (d.l_x / 2, 2500)
    src, dst = tmp_path / "current.h5", tmp_path / "readout.h5"
    currents = np.zeros((len(sites), 256))
    for k, w in shares(d, point).items():
        currents[k, 0] = w * 1e-15 / DT
    append_currents(
        src, sites, DT, EventCurrents(1, 0.0, currents, currents.sum(axis=1) * DT, 1.0)
    )

    def part(hit, margin):
        return part_of_row(d, names, hit, margin, row=ROW)

    def write(c):
        write_waveforms(
            src,
            dst,
            LOAD,
            c,
            None,
            None,
            circuit_values=values,
            pulse_edge=["rising"] * len(names),
            pre_window_s=0,
            post_window_s=0,
            part_of=part,
        )

    write(circuit)
    result = read_waveforms(dst)
    assert result.electrodes == names
    event = result.events[0]
    assert event.electrodes is not None
    direct = impulse_response(
        d, circuit, LOAD, [point], dt=DT, bins=event.voltage.shape[1]
    )[0, 4]
    np.testing.assert_allclose(event.voltage[event.electrodes.index(names[4])], direct)
    other, _ = device_circuit(strip(count=9, segments=8), names, row=ROW)
    with pytest.raises(ValueError, match="sources"):
        write(other)


@pytest.mark.parametrize("small_signal", [False, True])
@pytest.mark.parametrize("defect", ["missing", "duplicate", "extra"])
def test_invalid_site_list_fails_even_for_an_empty_file(tmp_path, defect, small_signal):
    d = strip()
    circuit, _ = device_circuit(d, channel_names(d), row=ROW)
    sites = current_channels(d)
    bad = sites[-1]
    if defect == "extra":
        bad = "guard"
        sites.append(bad)
    elif defect == "duplicate":
        sites.append(bad)
    else:
        sites.pop()
    path = tmp_path / "current.h5"
    with CurrentsWriter(path, sites, DT) as writer:
        writer.create()
    with pytest.raises(ValueError, match=bad):
        write_waveforms(
            path,
            tmp_path / "readout.h5",
            LOAD,
            circuit,
            None,
            None,
            pre_window_s=0,
            post_window_s=0,
            small_signal=small_signal,
        )


def test_strip_impulse_and_charge_plot_follow_named_contact_windows(monkeypatch):
    data = Detector("X1").device_dict
    contacts = data["read_out_contact"]
    contacts[0], contacts[1] = contacts[1], contacts[0]
    data["metal_resistance_ohm_per_cm"] = 100
    data["electrode_rc"] = {
        "segments": 1,
        "y_um": [[0, 2825]],
        "implant_resistance_ohm_per_cm": 4000,
        "bias_end": "high",
        "readout_end": "low",
    }
    d = Detector("X1", data)
    assert channel_names(d)[:2] == ["C06", "C05"]
    # C05 is still the first readout cell, after four uninstrumented pitches.
    assert shares(d, (4.5 * d.p_x, 0)) == {2: 1.0}
    assert shares(d, (5.5 * d.p_x, d.l_y)) == {1: 1.0}
    current = object.__new__(CalCurrent)
    current._device = d
    current.x_ele_num, current.y_ele_num = d.x_ele_num, d.y_ele_num
    current.l_x, current.p_x = d.l_x, d.p_x
    current.charge = np.zeros(len(current_channels(d)))
    current.charge[:4] = [1, 2, -2, -3]
    plots = []
    monkeypatch.setattr(
        "raser.core.current.draw.charge_collection_strip",
        lambda *args: plots.append(args[2]),
    )
    current.charge_collection_strip(None, 0)
    np.testing.assert_array_equal(plots[0][:2], [-5, 3])
    np.testing.assert_array_equal(current.charge[:4], [1, 2, -2, -3])


def test_scan_only_injects_at_grid_centres_inside_the_die():
    name = "SCIPP-DJ-LGAD-3x3-pixel"
    rc = {"grid": [11, 3], "contact": [0, 0, 1, 1], "sheet_resistance": 1000}
    d = Detector(name, dict(Detector(name).device_dict, electrode_rc=rc))
    points = scan_points(d)
    # Three 20 um pitches span 60 um on a 58 um die.
    np.testing.assert_allclose(points[:, 0], -1 + (np.arange(1, 32) + 0.5) * 20 / 11)
    for p in points:
        assert sum(shares(d, p).values()) == pytest.approx(1.0)
    with pytest.raises(ValueError, match="outside the device"):
        shares(d, (-0.1, 9.0))


def test_two_pixels_integrate_sites_before_thresholding(tmp_path):
    d = sheet(pixels=True)
    sites = current_channels(d)
    circuit, _ = device_circuit(d, channel_names(d))
    points = [(200, 400), (700, 400)]
    v = impulse_response(d, circuit, LOAD, points, dt=DT, bins=1000)
    np.testing.assert_array_equal(v[[0, 1], [1, 0]], 0)
    np.testing.assert_allclose(v[0, 0], v[1, 1])
    src = tmp_path / "current.h5"
    q = np.zeros(50)
    for k, w in shares(d, points[1]).items():
        q[k] = -w * 1e-15
    assert np.max(abs(q)) < 0.5e-15
    append_currents(src, sites, DT, EventCurrents(1, 0.0, q[:, None] / DT, q, 1.0))
    currents = read_currents(src)
    table = table_from_charges(currents, d, 0.5e-15, 0.9e-15)
    assert table.electrodes == channel_names(d)
    np.testing.assert_allclose(table.columns["charge"], [[0, -1e-15]])
    assert table.columns["selected"].tolist() == [True]
    currents.electrodes.reverse()
    with pytest.raises(ValueError, match="ordered"):
        table_from_charges(currents, d, 0.5e-15, 0.9e-15)


def test_signed_steps_conserve_every_electrode_in_every_bin():
    # Opposite weighting potential changes for the two electrodes.
    f = SimpleNamespace(get_w_p=lambda x, y, z, k: z / 50 if k == 0 else 1 - z / 50)
    d = strip(count=2, segments=2)
    contact = [{"name": "left"}, {"name": "right"}]
    path = np.array(
        [
            [d.l_x / 2, 0, 50, 0],
            [d.l_x / 2, 5000, 20, 1.5 * DT],
            [d.l_x / 2, 10000, 0, 3 * DT],
        ]
    )
    system = SimpleNamespace(
        paths=[path], carriers=[-100], remaining=[np.array([-90.0, -60.0])]
    )

    def binned(device, count):
        current = object.__new__(CalCurrent)
        current.read_ele_num = count
        current.read_out_contact = contact
        current.n_bin = 3
        current.t_start = 0
        current.t_end = 3 * DT
        current.t_bin = DT
        return current.binned(device, f, system)

    flat = binned(SimpleNamespace(), 2)
    per_site = binned(d, 6).reshape(2, 3, -1)
    np.testing.assert_allclose(per_site.sum(axis=1), flat, atol=0)
    np.testing.assert_allclose(per_site[0], -per_site[1], atol=0)
    assert per_site[0, 0, 1] == per_site[0, 1, 1] != 0
    assert per_site[0, 0, 3] == per_site[0, 2, 1] == 0
    path[:, :2] = [200, 500]
    with pytest.raises(ValueError, match="outside its cell"):
        binned(sheet(pixels=True), 50)
