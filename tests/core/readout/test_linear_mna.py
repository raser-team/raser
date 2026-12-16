"""Independent circuit checks, including a fine ngspice reference for the PWL drive."""

import numpy as np
import pytest
from scipy.constants import Boltzmann

from raser.core.field.device_circuit import DeviceCircuit, planar_circuit
from raser.core.readout import spice
from raser.core.readout.cable import Cable, read_cable
from raser.core.readout.circuit import named_chain


def test_pwl_on_a_slow_pole_has_no_wraparound():
    # Integrate each linear ramp exactly, including the ramp to the very
    # last bin. The 50 ns pole retains almost all its charge in this record.
    dt = 10e-12
    circuit = planar_circuit("top", 1e-9)
    current = np.zeros(127)
    current[[11, 48, 49, 126]] = [1e-4, -2e-5, 3e-5, 1e-4]
    (actual,) = spice.solve(named_chain("Termination50"), ["top"], dt, current, circuit)
    h = dt / (50 * 1e-9)
    decay = np.exp(-h)
    slope = 1 + np.expm1(-h) / h
    previous = voltage = 0.0
    expected = []
    for value in current:
        voltage = voltage * decay + 50 * (
            previous * (1 - decay) + slope * (value - previous)
        )
        previous = value
        expected.append(voltage)
    np.testing.assert_allclose(actual, expected, rtol=2e-9, atol=1e-18)


def test_noiseless_resistor_still_loads_the_inductor_and_the_dc_source():
    # An RL high pass. The 50 ohm noiseless shunt halves the resistance
    # seen by L and the signal, but only the termination injects noise.
    circuit = DeviceCircuit(
        ("Rquiet p 0 50 noisy=0", "L1 p 0 1n", "Ioffset 0 p dc 1u"),
        {"sense": ("0", "p")},
        {"sense": "p"},
    )
    chain = named_chain("Termination50")
    dt = 1e-11
    (voltage,) = spice.solve(chain, ["sense"], dt, np.full(100, 1e-6), circuit)
    h = dt * 25 / 1e-9
    expected = 25e-6 * (-np.expm1(-h)) / h * np.exp(-h * np.arange(100))
    np.testing.assert_allclose(voltage, expected, atol=1e-17)
    f, asd = spice.output_noise_spectrum(chain, circuit, 1e6, 1e11)
    z = 1 / (1 / 25 + 1 / (2j * np.pi * f * 1e-9))
    np.testing.assert_allclose(
        asd[0] ** 2, 4 * Boltzmann * 300.15 / 50 * abs(z) ** 2, rtol=1e-10, atol=0
    )


@pytest.mark.parametrize("delay", [0.25, 5.25])
def test_fractional_line_delay_integrates_to_the_departure_time(delay):
    component = read_cable("Belden8259")
    dt = 10e-12
    cable = Cable(component, {"top": component.velocity * dt * delay})
    circuit = planar_circuit("top", 1e-12)
    (voltage,) = spice.solve(
        named_chain("Termination50"), ["top"], dt, np.full(32, 1e-6), circuit, cable
    )
    # First arrival is three quarters of the way through the rising ramp.
    h = dt / (50 * 1e-12)
    first = 50e-6 * (0.75 + np.expm1(-0.75 * h) / h)
    assert voltage[int(delay)] == pytest.approx(first, rel=1e-8, abs=0)
    np.testing.assert_allclose(voltage[: int(delay)], 0, atol=1e-18)


def test_mismatched_cable_echoes_with_the_product_of_reflection_coefficients():
    # A 50 ohm line between two 100 ohm terminations. Each reflection
    # multiplies the outgoing voltage wave by 1/3.
    component = read_cable("Belden8259")
    dt = 1e-10
    cable = Cable(component, {"out": component.velocity * dt * 5})
    circuit = DeviceCircuit(("Rsource p 0 100",), {"in": ("0", "p")}, {"out": "p"})
    chain = named_chain("Termination50")
    chain["load"]["elements"]["R1"]["ohm"] = 100
    current = np.zeros(32)
    current[0] = 1e-6
    (voltage,) = spice.solve(chain, ["in"], dt, current, circuit, cable)
    expected = np.zeros_like(current)
    expected[[5, 15, 25]] = 1e-6 * 100 / 3 * 4 / 3 * np.array([1, 1 / 9, 1 / 81])
    np.testing.assert_allclose(voltage, expected, atol=1e-16)


@pytest.mark.ngspice
@pytest.mark.parametrize(
    "stage", ["BroadBandCividec", "Gali52", "ChargeSensitiveCremat", None]
)
def test_linear_signal_and_noise_match_fine_ngspice(stage, tmp_path, monkeypatch):
    chain = named_chain(f"{stage}+Termination50" if stage else "Termination50")
    circuit = planar_circuit("top", 1e-12)
    dt = 10e-12
    current = np.zeros(200)
    current[0] = 1e-15 / dt
    current[113] = -0.3e-15 / dt
    voltage = spice.solve(chain, ["top"], dt, current, circuit)
    freq, density = spice.output_noise_spectrum(chain, circuit, 1e3, 0.5 / dt)
    raw = tmp_path / "out.raw"
    deck = spice.write_netlist(chain, ["top"], dt, current, circuit, raw)
    tran = next(line for line in deck.splitlines() if line.startswith("tran "))
    fine = tran.rsplit(" ", 1)[0] + f" {dt / 64:.9g}"
    deck = deck.replace(tran, fine).replace(
        "method=gear", "method=gear reltol=1e-7 abstol=1e-16 vntol=1e-12"
    )
    reference = spice._run(deck, raw, dt, len(current), 1)
    assert np.abs(reference).max() > 0
    np.testing.assert_allclose(
        voltage, reference, atol=1e-4 * abs(reference).max(), rtol=0
    )
    monkeypatch.setattr("raser.core.readout.linear_mna.assemble", lambda *a, **kw: None)
    f, asd = spice.output_noise_spectrum(chain, circuit, 1e3, 0.5 / dt)
    np.testing.assert_allclose(freq, f, rtol=5e-9)
    np.testing.assert_allclose(density**2, asd**2, rtol=1e-6, atol=0)
