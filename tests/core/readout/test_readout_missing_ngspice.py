import numpy as np
import pytest

from raser.core.current.currents import EventCurrents, append_currents
from raser.core.device.build_device import Detector
from raser.core.field.circuit_parameters import device_row
from raser.core.field.device_circuit import planar_circuit
from raser.core.readout import draw_chain, network
from raser.core.readout.circuit import named_chain
from raser.core.readout.job import write_waveforms
from raser.core.readout.spice import (
    output_noise_spectrum,
    short_circuit_currents,
    solve,
)
from raser.core.readout.waveforms import read_noise_spectra, read_waveforms
from raser.supports.dependency import MissingDependency


@pytest.mark.parametrize("analysis", ["transient", "noise"])
def test_without_ngspice_the_readout_says_how_to_get_it(monkeypatch, analysis):
    monkeypatch.setattr("raser.core.readout.spice.shutil.which", lambda _: None)
    chain = named_chain("SantaCruz+Termination50")
    circuit = planar_circuit("top", 1e-12)

    with pytest.raises(MissingDependency, match="ngspice is not installed.*Install"):
        if analysis == "transient":
            solve(chain, ["top"], 5e-12, [np.zeros(10)], circuit)
        else:
            output_noise_spectrum(chain, circuit, 1e3, 1e9)


@pytest.fixture
def no_ngspice(monkeypatch):
    def forbidden():
        pytest.fail("A linear circuit tried to run ngspice")

    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr("raser.core.readout.spice._ngspice", forbidden)
    monkeypatch.setattr(network, "_ngspice", forbidden)


@pytest.mark.parametrize(
    "name, sign",
    [
        ("BroadBandCividec+Termination50", 1),
        ("Gali52+Termination50", -1),
        ("ChargeSensitiveCremat+Termination50", -1),
        ("Termination50", 1),
    ],
)
def test_linear_readout_without_ngspice(no_ngspice, name, sign, tmp_path):
    chain = named_chain(name)
    circuit = planar_circuit("top", 1e-12)
    dt = 10e-12
    current = np.zeros((1, 200))
    current[0, 0] = 1e-15 / dt
    wave = solve(chain, ["top"], dt, current, circuit)[0]
    assert sign * wave[np.argmax(abs(wave))] > 1e-5
    np.testing.assert_allclose(draw_chain.impulse_response(name, 1, bins=200), wave)
    frequencies, density = output_noise_spectrum(chain, circuit, 1e3, 0.5 / dt)
    assert np.all(density > 0)

    path = tmp_path / "current.h5"
    output = tmp_path / "readout.h5"
    append_currents(
        path, ["top"], dt, EventCurrents(1, 0.0, current, np.array([1e-15]), 0.0)
    )
    edge = "rising" if sign == 1 else "falling"
    for seed in (None, 42):
        write_waveforms(
            path,
            output,
            chain,
            circuit,
            seed,
            None,
            pulse_edge=[edge],
            pre_window_s=0,
            post_window_s=0,
        )
        (event,) = read_waveforms(output).events
        assert event.electrodes == ["top"]
        saved = event.voltage[0, : wave.size]
        if seed is None:
            np.testing.assert_allclose(saved, wave, atol=1e-15)
        else:
            assert np.std(saved - wave) > 0
            f, s = read_noise_spectra(output)
            np.testing.assert_array_equal(f, frequencies)
            np.testing.assert_array_equal(s, density)


def test_virtual_layer_without_ngspice(no_ngspice, tmp_path):
    detector = Detector("Virtual-HEPHY-SiC-AC-LGAD")
    nodes = [f"node{k + 1}" for k in range(detector.read_ele_num)]
    circuit, _ = device_row(detector, nodes)
    chain = named_chain("BroadBandCividec+Termination50")
    points = network.scan_points(detector)
    left, middle, right = network.impulse_response(
        detector, circuit, chain, points[[2, 7, 12]]
    )
    assert middle[1].max() > middle[0].max() > 0
    assert left[0].max() > left[2].max()
    np.testing.assert_allclose(left, right[::-1], atol=1e-11)
    _, density = output_noise_spectrum(chain, circuit, 1e3, 5e10)
    np.testing.assert_allclose(density[0], density[2], rtol=1e-8, atol=0)
    assert (density > 0).all()
    (y,) = network.admittance(circuit, [1e9])
    np.testing.assert_allclose(y, y.T, atol=1e-15)
    assert y[1, 1].real > 0
    short = np.zeros((len(nodes), 256))
    short[7, 0] = 1e-4
    response = short_circuit_currents(nodes, 1e-11, short, circuit)
    assert response[1].max() > response[0].max() > 0

    # Drive more nodes than there are readouts. The response is a linear
    # superposition even with reversed input order and a delayed second hit.
    current = np.zeros((len(nodes), 2000))
    current[[1, 2, 3], 0] = 1e-4
    current[[7, 12], 13] = 1e-4
    expected = network.impulse_response(detector, circuit, chain, points[1:4]).sum(
        axis=0
    )
    expected[:, 13:] += (middle + right)[:, :-13]
    dt = 1e-11
    source = tmp_path / "current.h5"
    out = tmp_path / "readout.h5"
    event = EventCurrents(1, 0.0, current[::-1], current[::-1].sum(axis=1) * dt, 0.0)
    append_currents(source, nodes[::-1], dt, event)
    write_waveforms(
        source,
        out,
        chain,
        circuit,
        None,
        None,
        pulse_edge=["rising"] * 3,
        pre_window_s=0,
        post_window_s=0,
    )
    (actual,) = read_waveforms(out).events
    np.testing.assert_allclose(actual.voltage, expected, rtol=1e-9, atol=1e-13)
