import numpy as np
import pytest

from raser.core.field.device_circuit import DeviceCircuit
from raser.core.readout.cable import Cable, read_cable
from raser.core.readout.circuit import named_chain
from raser.core.readout.spice import _run
from raser.core.readout.spice import output_noise_spectrum
from raser.core.readout.spice import short_circuit_currents
from raser.core.readout.spice import solve
from raser.core.readout.spice import write_netlist
from raser.core.readout.spice import write_short_circuit_netlist

pytestmark = pytest.mark.ngspice

LOAD_OHM = 50.0
TAU_S = 10e-12 * LOAD_OHM  # 10 pF device on the load
DT_S = 5e-12
# the current source sits across the 10 pF, between the electrode and ground
FULLY_DEPLETED = DeviceCircuit(
    lines=("C1 pad 0 10p",), sources={"top": ("pad", "0")}, outputs={"top": "pad"}
)


# an amplifier that is a wire, on a resistive load: the device sees the load
WIRE = {
    "ports": {"in": "a", "out": "b"},
    "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
}
LOAD = {
    "ports": {"in": "a"},
    "elements": {"R1": {"between": ["a", "0"], "ohm": LOAD_OHM}},
}
ON_THE_LOAD = {"stages": {"wire": WIRE}, "load": LOAD}


def _times():
    # starts before zero, as the current of a 2D device does
    return -1e-9 + (np.arange(1000) + 0.5) * DT_S


def _rc_step_response(times, current_a):
    """Voltage on R parallel C for a current step at t = 0 drawn out of the node."""
    return -current_a * LOAD_OHM * (1 - np.exp(-np.clip(times, 0, None) / TAU_S))


def test_flat_zero_stretches_keep_both_ramps_and_the_full_transient(tmp_path):
    current = np.array([0, 0, 1, 0, 0, 0, -2, 0, 0]) * 1e-6
    raw = tmp_path / "out.raw"
    args = (["top"], DT_S, current, FULLY_DEPLETED, raw)
    deck = write_netlist(ON_THE_LOAD, *args, compress_zeros=True)
    source = deck.split("PWL(")[1].split(")")[0]
    knots = np.fromstring(source, sep=" ").reshape(-1, 2)
    # Include the leading quiet bin. Only bins 0, 4 and 8 are redundant.
    times = (np.arange(10) + 0.5) * DT_S
    values = np.r_[0.0, current]
    assert knots[:, 0] == pytest.approx(times[[0, 2, 3, 4, 6, 7, 8]], abs=1e-24)
    dense = " ".join(f"{t:.9g} {i:.9g}" for t, i in zip(times, values, strict=True))
    old = np.fromstring(dense, sep=" ").reshape(-1, 2)
    np.testing.assert_array_equal(np.interp(old[:, 0], *knots.T), values)
    t, i = knots.T
    charge = np.sum(0.5 * (i[:-1] + i[1:]) * np.diff(t))
    assert charge == pytest.approx(current.sum() * DT_S, rel=1e-12, abs=0)
    original = write_netlist(ON_THE_LOAD, *args)
    assert original == deck.replace(source, dense)
    assert f"PWL({dense})" in write_short_circuit_netlist(*args)
    reference = _run(original, raw, DT_S, len(current), 1)
    actual = _run(deck, raw, DT_S, len(current), 1)
    np.testing.assert_allclose(
        actual, reference, rtol=0, atol=1e-4 * abs(reference).max()
    )


def test_delayed_edge_on_a_terminated_cable_matches_a_fine_dense_solve(tmp_path):
    cable = Cable(read_cable("Belden8259"), {"top": 1.0})
    chain = named_chain("Termination50")
    times = _times()
    pulse = np.where(times > 0, 1e-6 * np.exp(-times / 1e-9), 0.0)
    delay = cable.delay_s("top") / DT_S
    current = np.pad(pulse, (0, int(np.ceil(delay))))
    raw = tmp_path / "out.raw"
    deck = write_netlist(
        chain, ["top"], DT_S, current, FULLY_DEPLETED, raw, cable, compress_zeros=True
    )
    actual = _run(deck, raw, DT_S, len(current), 1)[0]
    assert np.argmin(actual) > delay
    # The 0.5 ns RC time is half the decay time, giving a peak of I(0) R / 2.
    assert actual.min() == pytest.approx(-25e-6, rel=1e-4)

    # Keep the same bin centres and transmission line, restoring every PWL knot.
    source = deck.split("PWL(")[1].split(")")[0]
    dense = " ".join(
        f"{(k + 0.5) * DT_S:.9g} {value:.9g}"
        for k, value in enumerate(np.r_[0.0, current])
    )
    tran = next(line for line in deck.splitlines() if line.startswith("tran "))
    fine = tran.rsplit(" ", 1)[0] + f" {DT_S / 32:.9g}"
    reference = _run(
        deck.replace(source, dense).replace(tran, fine), raw, DT_S, len(current), 1
    )[0]
    peak = abs(reference).max()
    assert peak > 0
    # The largest error is at the delayed corner, about 1.7e-4 on ngspice 46.
    np.testing.assert_allclose(actual, reference, rtol=0, atol=2e-4 * peak)


def test_rc_step_response_on_the_time_axis_of_the_current():
    times = _times()
    step = np.where(times > 0, 1e-6, 0.0)

    voltage = solve(ON_THE_LOAD, ["top"], DT_S, [step], FULLY_DEPLETED)

    assert voltage.shape == (1, times.size)
    assert voltage[0] == pytest.approx(_rc_step_response(times, 1e-6), abs=5e-8)


def test_each_electrode_answers_its_own_current():
    # the right electrode has twice the capacitance, so twice the time constant
    circuit = DeviceCircuit(
        lines=("C1 a 0 10p", "C2 b 0 20p"),
        sources={"left": ("a", "0"), "right": ("b", "0")},
        outputs={"left": "a", "right": "b"},
    )
    times = _times()
    step = np.where(times > 0, 1e-6, 0.0)
    after = np.clip(times, 0, None)

    # the currents come in another order than the circuit names its outputs,
    # which give the order of the voltages
    voltage = solve(ON_THE_LOAD, ["right", "left"], DT_S, [-2 * step, step], circuit)

    right = 2e-6 * LOAD_OHM * (1 - np.exp(-after / (2 * TAU_S)))
    assert voltage[1] == pytest.approx(right, abs=1e-7)
    assert voltage[0] == pytest.approx(_rc_step_response(times, 1e-6), abs=5e-8)


def test_a_spiceinit_that_asks_wrdata_for_another_table_changes_nothing(
    tmp_path, monkeypatch
):
    circuit = DeviceCircuit(
        lines=("C1 a 0 10p", "C2 b 0 20p"),
        sources={"left": ("a", "0"), "right": ("b", "0")},
        outputs={"left": "a", "right": "b"},
    )
    # Test the ngspice table format even on this simple calibration circuit.
    monkeypatch.setattr("raser.core.readout.linear_mna.assemble", lambda *a, **kw: None)
    step = np.where(_times() > 0, 1e-6, 0.0)
    plain = solve(ON_THE_LOAD, ["left", "right"], DT_S, [step, -2 * step], circuit)
    frequencies, noise = output_noise_spectrum(ON_THE_LOAD, circuit, 1e3, 1e9)

    # ngspice reads the .spiceinit of the folder it is run in: one time
    # column for all vectors, under a line of their names
    (tmp_path / ".spiceinit").write_text("set wr_singlescale\nset wr_vecnames\n")
    monkeypatch.chdir(tmp_path)
    set_by_the_user = solve(
        ON_THE_LOAD, ["left", "right"], DT_S, [step, -2 * step], circuit
    )

    assert np.array_equal(set_by_the_user, plain)
    actual, spectrum = output_noise_spectrum(ON_THE_LOAD, circuit, 1e3, 1e9)
    np.testing.assert_array_equal(actual, frequencies)
    np.testing.assert_array_equal(spectrum, noise)


@pytest.mark.parametrize(
    "second",
    [
        [[1e3, 1e-9], [3e3, 1e-9]],
        [[1e3, 1e-9], [np.inf, 1e-9]],
        [[1e3, 1e-9], [2e3, np.nan]],
        [[1e3, 1e-9, 0], [2e3, 1e-9, 0]],
        [[1e3, 1e-9]],
    ],
)
def test_noise_refuses_inconsistent_tables(monkeypatch, second):
    circuit = DeviceCircuit(
        lines=("C1 a 0 10p", "C2 b 0 20p"),
        sources={"left": ("a", "0"), "right": ("b", "0")},
        outputs={"left": "a", "right": "b"},
    )
    tables = iter([[[1e3, 1e-9], [2e3, 1e-9]], second])
    monkeypatch.setattr(np, "loadtxt", lambda *args, **kwargs: np.array(next(tables)))
    with pytest.raises(RuntimeError, match="ngspice"):
        output_noise_spectrum(named_chain("SantaCruz+Termination50"), circuit, 1e3, 2e3)


def test_noise_refuses_an_empty_two_column_table(monkeypatch):
    monkeypatch.setattr(np, "loadtxt", lambda *args, **kwargs: np.empty((0, 2)))
    with pytest.raises(RuntimeError, match="Invalid ngspice noise table"):
        output_noise_spectrum(
            named_chain("SantaCruz+Termination50"), FULLY_DEPLETED, 1e3, 2e3
        )


def test_currents_on_rc_nodes_are_read_out_on_a_strip_they_lie_beside():
    # two RC nodes of a resistive layer, each with 1 pF to the back: the near one
    # is under the strip, the far one 10 kOhm away from it. Each brings 1 fC;
    # all of it leaves through the 50 Ohm load of the strip, that of the far
    # RC node later, after it has crossed the 10 kOhm
    circuit = DeviceCircuit(
        lines=("Cnear strip 0 1p", "Cfar far 0 1p", "Rlayer far strip 10k"),
        sources={"near": ("0", "strip"), "far": ("0", "far")},
        outputs={"strip": "strip"},
    )
    dt = 20e-12
    times = (np.arange(10000) + 0.5) * dt
    pulse = np.where((times > 0.1e-9) & (times < 0.2e-9), 1e-15 / 0.1e-9, 0.0)
    quiet = np.zeros(times.size)

    near = solve(ON_THE_LOAD, ["near", "far"], dt, [pulse, quiet], circuit)
    far = solve(ON_THE_LOAD, ["far", "near"], dt, [pulse, quiet], circuit)

    assert near.shape == far.shape == (1, times.size)
    for voltage in (near[0], far[0]):
        assert np.sum(voltage) * dt / LOAD_OHM == pytest.approx(1e-15, rel=0.01, abs=0)
    # the far RC node empties through 10 kOhm into the strip: in about 10 ns,
    # the near one through the load in less than one
    arrival = [np.sum(times * v[0]) / np.sum(v[0]) for v in (near, far)]
    assert arrival[0] < 1e-9
    assert arrival[1] == pytest.approx(10e-9, rel=0.1)
    with pytest.raises(ValueError, match="current sources"):
        solve(ON_THE_LOAD, ["strip"], dt, [pulse], circuit)


def test_circuit_is_at_rest_before_a_current_that_fills_the_first_bin():
    step = 5e-12
    times = (np.arange(1000) + 0.5) * step
    constant = np.full(times.size, 1e-6)

    voltage = solve(ON_THE_LOAD, ["top"], step, [constant], FULLY_DEPLETED)

    # the current starts at the left edge of the first bin, t = 0
    assert voltage[0] == pytest.approx(_rc_step_response(times, 1e-6), abs=5e-8)


def test_stages_follow_one_another_from_the_sensor_to_the_load():
    # 100 Ohm in series, then 100 Ohm across the line, then the 100 Ohm load:
    # the 10 pF device sees 150 Ohm, the load a third of its voltage
    series = {
        "ports": {"in": "a", "out": "b"},
        "elements": {"R1": {"between": ["a", "b"], "ohm": 100.0}},
    }
    across = {
        "ports": {"in": "a", "out": "b"},
        "elements": {
            "R1": {"between": ["a", "0"], "ohm": 100.0},
            "R2": {"between": ["a", "b"], "ohm": 1e-6},
        },
    }
    load = {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 100.0}},
    }
    chain = {"stages": {"series": series, "across": across}, "load": load}
    times = _times()
    step = np.where(times > 0, 1e-6, 0.0)

    voltage = solve(chain, ["top"], DT_S, [step], FULLY_DEPLETED)

    after = np.clip(times, 0, None)
    expected = -1e-6 * 50.0 * (1 - np.exp(-after / (150.0 * 10e-12)))
    assert voltage[0] == pytest.approx(expected, abs=5e-8)


def test_short_circuit_current_of_a_sensor_that_is_not_fully_depleted():
    # the depleted layer C1 from the electrode to an inner node, the
    # undepleted layer R2 parallel C2 from there to ground, the current source
    # across C1, drawing the current I out of the electrode after t = 0. The
    # short then feeds I (1 - C1 / (C1 + C2) exp(-t / tau)) into the electrode,
    # tau = R2 (C1 + C2).
    circuit = DeviceCircuit(
        lines=("C1 pad inner 10p", "R2 inner 0 100", "C2 inner 0 20p"),
        sources={"top": ("pad", "inner")},
        outputs={"top": "pad"},
    )
    times = -1e-9 + (np.arange(2000) + 0.5) * DT_S
    step = np.where(times > 0, 1e-6, 0.0)

    into_short = short_circuit_currents(["top"], DT_S, [step], circuit)

    after = np.clip(times, 0, None)
    expected = -1e-6 * np.where(times > 0, 1 - 10 / 30 * np.exp(-after / 3e-9), 0.0)
    # the current jumps within the first bin after zero: compare off that bin
    off_the_jump = (times < 0) | (times > 5e-12)
    assert into_short.shape == (1, times.size)
    assert into_short[0][off_the_jump] == pytest.approx(
        expected[off_the_jump], abs=1e-9
    )


def test_output_noise_of_a_resistor_on_a_capacitor():
    # each electrode has its capacitance on the 50 Ohm load, at 300.15 K: the
    # noise is that of the resistor, sqrt(4 k T R), up to 1 / (2 pi R C), and
    # its rms is sqrt(k T / C) whatever the resistor
    circuit = DeviceCircuit(
        lines=("C1 a 0 10p", "C2 b 0 40p"),
        sources={"left": ("0", "a"), "right": ("0", "b")},
        outputs={"left": "a", "right": "b"},
    )
    k_t = 1.380649e-23 * 300.15

    frequencies, density = output_noise_spectrum(ON_THE_LOAD, circuit, 1e3, 1e13)

    assert density[:, 0] == pytest.approx(np.sqrt(4 * k_t * LOAD_OHM), rel=1e-3)
    power = density**2
    # trapezoids between the frequencies
    rms = np.sqrt(
        np.sum((power[:, 1:] + power[:, :-1]) / 2 * np.diff(frequencies), axis=1)
    )
    assert rms == pytest.approx(np.sqrt(k_t / np.array([10e-12, 40e-12])), rel=5e-3)


def test_chain_without_a_stage_has_the_load_on_the_sensor():
    times = _times()
    step = np.where(times > 0, 1e-6, 0.0)

    voltage = solve({"stages": {}, "load": LOAD}, ["top"], DT_S, [step], FULLY_DEPLETED)

    assert voltage[0] == pytest.approx(_rc_step_response(times, 1e-6), abs=5e-8)


def test_a_run_keeps_only_the_outputs_it_writes(tmp_path):
    # ngspice keeps every node of every step unless told which: a row of some
    # hundred strips does not fit
    circuit = DeviceCircuit(
        lines=("C1 a 0 10p", "C2 b 0 20p"),
        sources={"left": ("a", "0"), "right": ("b", "0")},
        outputs={"left": "a", "right": "b"},
    )
    netlist = write_netlist(
        ON_THE_LOAD, ["left", "right"], DT_S, np.zeros((2, 10)), circuit, tmp_path / "x"
    )

    saved = [line for line in netlist.splitlines() if line.startswith(".save")]
    assert saved == [".save v(out1) v(out2)"]


@pytest.mark.parametrize("compress_zeros", [False, True])
def test_zero_current_source_stays_addressable_by_other_elements(compress_zeros):
    circuit = DeviceCircuit(
        lines=(
            "C1 p1 0 1p",
            "C2 p2 0 1p",
            "C3 p3 0 1p",
            "R12 p1 p2 500",
            "R23 p2 p3 500",
            "Bmonitor sense 0 V=i(I2)*1000",
        ),
        sources={"s1": ("0", "p1"), "s2": ("0", "p2"), "s3": ("0", "p3")},
        outputs={"s1": "p1", "s2": "p2", "s3": "p3", "monitor": "sense"},
    )
    times = -0.5e-9 + (np.arange(128) + 0.5) * DT_S
    pulse = np.where((times > 0) & (times < 0.1e-9), 1e-6, 0.0)
    zero = np.zeros_like(pulse)

    names = ["s1", "s2", "s3"]
    currents = [pulse, zero, zero]
    args = (ON_THE_LOAD, names, DT_S, currents, circuit)
    deck = write_netlist(*args, "out.raw", compress_zeros=compress_zeros)
    assert "I2 0 p2 DC 0" in deck.splitlines()
    voltage = solve(*args, compress_zeros=compress_zeros)

    assert voltage.shape == (4, 128)
    assert np.max(np.abs(voltage[0])) > 1e-6
    assert voltage[3] == pytest.approx(0.0, abs=1e-15)
