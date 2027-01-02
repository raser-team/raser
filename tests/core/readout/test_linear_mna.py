"""Independent circuit checks, including a fine ngspice reference for the PWL drive."""

import numpy as np
import pytest
from scipy import signal, sparse
from scipy.constants import Boltzmann

from raser.core.field.device_circuit import (
    DeviceCircuit,
    planar_circuit,
    row_of_electrodes,
)
from raser.core.readout import linear_mna, spice
from raser.core.readout.cable import Cable, read_cable
from raser.core.readout.circuit import named_chain
from raser.supports.dependency import MissingDependency


def test_gadomski_dc_strip_near_and_far():
    """Gadomski et al., NIM A 326 (1993) 239, Figs. 1–2, Sec. 4.1.
    DOI 10.1016/0168-9002(93)90358-O. Check the simplified line, not the
    laser or the amplifier. The same 1 fC triangular test pulse drives both sites.
    """
    length, near = 7.8, 0.5  # cm from the readout
    r, c = 100.0, 1.6e-12  # ohm/cm (estimated), F/cm
    # Eight T sections per cm with the last one shortened to end at 78 mm.
    edges = np.append(np.arange(0, length, 1 / 8), length)
    lines = ["Rload n0 0 50"]
    for i, dx in enumerate(np.diff(edges)):
        lines.extend(
            [
                f"Ra{i} n{i} m{i} {r * dx / 2}",
                f"C{i} m{i} 0 {c * dx}",
                f"Rb{i} m{i} n{i + 1} {r * dx / 2}",
            ]
        )
    model = linear_mna.assemble(lines, ["n0"])
    dt = 10e-12
    t = np.arange(12001) * dt
    drive = np.interp(t, [0, 1e-9, 2e-9], [0, 1e-6, 0])

    def pulse(x):
        (index,) = np.flatnonzero(edges == x)
        (voltage,) = model.transient([("0", f"n{index}")], dt, drive[None, :])
        return voltage / 50

    a, b = pulse(near), pulse(length)
    assert b.max() < a.max()
    assert b.argmax() > a.argmax()
    assert (b >= b.max() / 2).sum() > (a >= a.max() / 2).sum()
    np.testing.assert_allclose([a.sum() * dt, b.sum() * dt], 1e-15, rtol=1e-6, atol=0)
    # First moment of a uniform open-ended RC line. The drive and load
    # contribute equally to both centroids and cancel in the difference.
    lag = np.average(t, weights=b) - np.average(t, weights=a)
    assert lag == pytest.approx(r * c * (length - near) ** 2 / 2, rel=1e-6, abs=0)
    for current in (a, b):
        print(
            "peak (nA), peak time and FWHM (ns), charge (fC)",
            current.max() * 1e9,
            t[current.argmax()] * 1e9,
            (current >= current.max() / 2).sum() * dt * 1e9,
            current.sum() * dt * 1e15,
        )
    print("centroid lag (ns)", lag * 1e9)


@pytest.mark.parametrize("ground", ["gnd", "GND"])
@pytest.mark.parametrize("helper", [True, False])
def test_ground_is_global_for_the_pulse_and_johnson_noise(ground, helper):
    load = f"R1 pad {ground} 50"
    if helper:
        load = f".subckt term p\nR1 p {ground} 50\n.ends\nXload pad term"
    circuit = linear_mna.assemble([load, "C1 pad 0 1p"], ["pad"])
    current = np.zeros((1, 200))
    current[0, 0] = 1e-4
    (wave,) = circuit.transient([("0", "pad")], 1e-11, current)
    # Exact voltage after the rising and falling ramps of one PWL impulse.
    h = 1e-11 / (50 * 1e-12)
    assert wave.max() == pytest.approx(50 * 1e-4 * np.expm1(-h) ** 2 / h)
    assert abs(wave[-1]) < 1e-18
    f = np.array([1e6, 1e10])
    expected = 4 * Boltzmann * 300.15 * 50 / (1 + (2 * np.pi * f * 50e-12) ** 2)
    np.testing.assert_allclose(circuit.spectrum(f, [0])[0] ** 2, expected, rtol=1e-10)


@pytest.mark.parametrize("value, farads", [("2000000a", 2e-12), ("1mil", 25.4e-6)])
def test_helper_capacitance_uses_spice_scale_factors(value, farads):
    helper = f".subckt cap n\nC1 n GND {value}\n.ends\nX1 pad cap"
    circuit = linear_mna.assemble([helper], ["pad"], ports=True)
    f = np.array([1e6, 1e9])
    np.testing.assert_allclose(circuit.admittance(f)[:, 0, 0], 2j * np.pi * f * farads)


@pytest.mark.parametrize(
    "element",
    [
        ".model rmod r",
        "R1 p 0 rmod 50",
        "R1 p 0 50 tc1=0.1",
        "R1 p 0 tc1=5",
        "C1 p 0 ic=5",
        "R1 p 0 noisy=0",
        "R1 p 0 50 dtemp=10 dtemp=20",
        "R1 p 0 50 m=2",
        "C1 p 0 1p ic=1",
        "L1 p 0 1n ic=1m",
        "K1 L1 L2 0.5",
        "F1 p 0 V1 2",
        "G1 p 0 p 0 1m",
        "H1 p 0 V1 2",
        "B1 p 0 v=v(p)*2",
        "E1 q 0 poly(1) p 0 0 2",
        "E1 q 0 value={v(p)*2}",
        "E1 q 0 p 0 2 max=5",
        "V1 q 0 pulse(0 1 0 1n 1n 1n 2n)",
        "V1 q 0 sin(0,1,1k)",
        "V1 q 0 dc 1 ac 1",
        ".ic v(p)=1",
        ".nodeset v(p)=1",
        ".param r=50",
        ".temp 80",
        ".options gmin=1e-9",
        "D1 p 0 dmod",
        "+ noisy=0",
        "T1 p 0 q 0 z0=50 f=1g nl=0.25",
        "T1 p 0 q 0 td=1n z0=50",
        ".subckt s a b r=5\nR1 a b 50\n.ends\nX1 p 0 s",
        ".subckt s a b\nR1 a b 50\n.ends\nX1 p 0 s r=5",
        ".subckt outer a\n.subckt inner b\n.ends\nR9 p 0 1\n.ends",
        "R0 p x 0\nR1 x 0 50",
        "R0 p x -10\nR1 x 0 60",
        "R9 u w 1k",
    ],
)
def test_ngspice_handles_decks_outside_the_linear_subset(element):
    assert linear_mna.assemble(["Rload p 0 50", element], ["p"]) is None


def test_dc_bias_with_a_capacitively_isolated_pad_requires_ngspice():
    lines = ["C1 pad 0 1p", "Cin pad x 1n", "Rin x 0 50", "Vbias rail 0 dc 1"]
    assert linear_mna.assemble(lines, ["x"]) is None
    # Without DC excitation the pad integrates the current from zero.
    circuit = linear_mna.assemble(["C1 pad 0 1p"], ["pad"])
    (wave,) = circuit.transient([("GND", "pad")], 1e-11, np.array([[1e-4, 0]]))
    np.testing.assert_allclose(wave, [0.5e-3, 1e-3])


@pytest.mark.parametrize("lines", [["V1 p 0 1", "V2 p 0 1"], ["R1 p 0 1e20"]])
def test_singular_and_ill_conditioned_circuits_fail_explicitly(lines):
    circuit = linear_mna.assemble(lines, ["p"])
    with pytest.raises(RuntimeError, match="singular|ill-conditioned"):
        circuit.transient([("0", "p")], 1e-11, np.ones((1, 2)))


@pytest.mark.parametrize("delta", [0.0, np.finfo(float).eps])
def test_equilibrated_solve_rejects_singular_and_ill_conditioned_matrix(delta):
    matrix = np.array([[1e12, 1e12], [1, 1 + delta]])
    with pytest.raises(RuntimeError, match="singular|ill-conditioned"):
        linear_mna._solve(matrix, np.ones((2, 1)), "test", equilibrate=True)


def test_unknown_source_node_has_a_diagnostic():
    circuit = linear_mna.assemble(["R1 p 0 50"], ["p"])
    with pytest.raises(ValueError, match="source.*missing"):
        circuit.transient([("missing", "p")], 1e-11, np.ones((1, 2)))


def test_nonfinite_port_solution_is_rejected(monkeypatch):
    circuit = linear_mna.assemble(["C1 p 0 1p"], ["p"], ports=True)
    monkeypatch.setattr(np.linalg, "solve", lambda a, b: np.full_like(b, np.nan))
    with pytest.raises(RuntimeError, match="Nonfinite linear admittance"):
        circuit.admittance(np.array([1e9]))


@pytest.mark.parametrize("limit", ["order", "response", "history", "short"])
def test_large_transients_select_ngspice_before_dense_allocation(limit, monkeypatch):
    monkeypatch.setenv("PATH", "")
    circuit = planar_circuit("top", 1e-12)
    chain = named_chain("Termination50")
    current = np.full(32, 1e-6)
    cable = None
    if limit == "order":
        monkeypatch.setattr(linear_mna, "MAX_TRANSIENT_ORDER", 1)
    elif limit == "history":
        cable = Cable(read_cable("Belden8259"), {"top": 1.0})
        monkeypatch.setattr(linear_mna, "MAX_ARRAY_BYTES", 4096)
    else:
        monkeypatch.setattr(linear_mna, "MAX_ARRAY_BYTES", 256)
    with pytest.raises(MissingDependency, match="ngspice is not installed"):
        if limit == "short":
            spice.short_circuit_currents(["top"], 1e-11, current, circuit)
        else:
            spice.solve(chain, ["top"], 1e-11, current, circuit, cable)


def test_strip_noise_keeps_sparse_coupling_and_symmetry_across_output_batches():
    names = [f"s{k}" for k in range(32)]
    row = row_of_electrodes(
        [planar_circuit(s, 1.8e-12) for s in names], [0.7e-12, 0.1e-12]
    )
    chain = named_chain("BroadBandCividec+Termination50")
    lines, outputs = spice._chain(chain, row)
    circuit = linear_mna.assemble(lines[1:], outputs)
    for matrix in (circuit.g, circuit.c):
        assert sparse.isspmatrix_csc(matrix)
        assert matrix.nnz < 10 * matrix.shape[0]
    f = np.array([1e3, 1e9, 5e10])
    noise = circuit.spectrum(f, range(len(names)))
    np.testing.assert_allclose(noise, noise[::-1], rtol=1e-10)
    assert noise[0, 1] != pytest.approx(noise[16, 1], rel=1e-3, abs=0)
    np.testing.assert_allclose(circuit.spectrum(f, [16, 0]), noise[[16, 0]])


def _capacitor_echoes(current, dt, capacitance, flight, load):
    """Trapezoidal reference for Z C dV/dt + V = Z I + 2 V_back.

    Advance one round trip at a time. The load returns gamma times
    the previous outgoing voltage, V_fwd = V - V_back.
    """
    steps = 1000 if len(current) < 1000 else 200
    lag = round(flight * steps)
    assert lag == pytest.approx(flight * steps)
    gamma = (load - 50) / (load + 50)
    h = dt / steps / (2 * 50 * capacitance)
    grid = np.arange(len(current) * steps + 1)
    drive = 50 * np.interp(grid / steps, np.arange(len(current) + 1), np.r_[0, current])
    forward = np.zeros_like(drive)
    state = np.zeros(1)
    for start in range(0, len(drive), 2 * lag):
        pulse = drive[start : start + 2 * lag]
        back = (
            gamma * forward[start - 2 * lag : start - 2 * lag + len(pulse)]
            if start
            else 0
        )
        voltage, state = signal.lfilter(
            [h, h], [1 + h, h - 1], pulse + 2 * back, zi=state
        )
        forward[start : start + len(pulse)] = voltage - back
    return (1 + gamma) * np.interp(grid[steps::steps] - lag, grid, forward, left=0)


@pytest.mark.parametrize(
    "capacitance, flight, load, bins",
    [
        (1e-12, 3, 1e6, 300),
        (1e-12, 3.37, 1e6, 300),
        (1e-12, 3.375, 1e6, 300),  # fractional even on the substep grid
        (10e-12, 33.7, 75, 600),
        (1e-12, 505.4, 1e6, 4000),
        (10e-12, 505.4, 75, 4000),
    ],
)
def test_reflections_at_a_capacitor_and_a_mismatched_load(
    capacitance, flight, load, bins, monkeypatch
):
    monkeypatch.setenv("PATH", "")
    dt = 10e-12
    component = read_cable("Belden8259")
    cable = Cable(component, {"top": component.velocity * dt * flight})
    chain = named_chain("Termination50")
    chain["load"]["elements"]["R1"]["ohm"] = load
    current = np.zeros(bins)
    current[5:15] = 1e-5
    expected = _capacitor_echoes(current, dt, capacitance, flight, load)
    (wave,) = spice.solve(
        chain, ["top"], dt, current, planar_circuit("top", capacitance), cable
    )
    assert np.abs(wave - expected).max() < 1e-3 * np.abs(expected).max()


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


@pytest.mark.parametrize("delay", [0.0075, 0.25, 5.25, 5.2575])
def test_fractional_line_delay_integrates_to_the_departure_time(delay):
    component = read_cable("Belden8259")
    dt = 10e-12
    cable = Cable(component, {"top": component.velocity * dt * delay})
    circuit = planar_circuit("top", 1e-12)
    (voltage,) = spice.solve(
        named_chain("Termination50"), ["top"], dt, np.full(32, 1e-6), circuit, cable
    )
    # Integrate the rising ramp up to the exact first departure.
    h = dt / (50 * 1e-12)
    fraction = 1 - delay % 1
    first = 50e-6 * (fraction + np.expm1(-fraction * h) / h)
    assert voltage[int(delay)] == pytest.approx(first, rel=1e-8, abs=0)
    np.testing.assert_allclose(voltage[: int(delay)], 0, atol=1e-18)


@pytest.mark.parametrize("dt", [1e-12, 10e-12, 100e-12])
@pytest.mark.parametrize(
    "part", [1e-9, 1e-8, 1e-7, 1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 0.1, 1]
)
def test_cremat_cable_near_integer_substep(dt, part, monkeypatch):
    monkeypatch.setenv("PATH", "")
    component = read_cable("Belden8259")
    cable = Cable(component, {"top": component.velocity * dt * (506 - part) / 100})
    current = np.zeros(32)
    current[5:15] = 1e-5
    chain = named_chain("ChargeSensitiveCremat+Termination50")
    circuit = planar_circuit("top", 1e-12)
    (wave,) = spice.solve(chain, ["top"], dt, current, circuit, cable)
    assert np.isfinite(wave).all()
    assert np.abs(wave).max() > 0
    monkeypatch.setattr(linear_mna, "LINE_STEPS", 1000)
    (reference,) = spice.solve(chain, ["top"], dt, current, circuit, cable)
    assert np.abs(wave - reference).max() < 1e-3 * np.abs(reference).max()


def test_cremat_cable_near_integer_substep_matches_fine_reference(monkeypatch):
    monkeypatch.setenv("PATH", "")
    dt = 10e-12
    component = read_cable("Belden8259")
    cable = Cable(component, {"top": component.velocity * 5.059999e-11})
    current = np.zeros(80)
    current[5:15] = 1e-5
    chain = named_chain("ChargeSensitiveCremat+Termination50")
    circuit = planar_circuit("top", 1e-12)
    (wave,) = spice.solve(chain, ["top"], dt, current, circuit, cable)
    monkeypatch.setattr(linear_mna, "LINE_STEPS", 1000)
    (reference,) = spice.solve(chain, ["top"], dt, current, circuit, cable)
    assert np.abs(wave - reference).max() < 1e-3 * np.abs(reference).max()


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
