import math

import numpy as np
import pytest
from readout_pwl import pwl_sources

from raser.core.current.currents import EventCurrents, append_currents
from raser.core.field.device_circuit import planar_circuit
from raser.core.readout.circuit import named_chain
from raser.core.readout.job import write_waveforms
from raser.core.readout.spice import solve
from raser.core.readout.window import PROBE_CHARGE_C, SETTLED, post_window
from raser.core.readout.waveforms import read_waveforms

pytestmark = pytest.mark.ngspice

DT_S = 100e-12
# one pole: the 10 pF of the probe on 1 kOhm, a time constant of 10 ns
TAU_S = 1000.0 * 10e-12
POLE = {
    "stages": {
        "wire": {
            "ports": {"in": "a", "out": "b"},
            "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
        }
    },
    "load": {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 1000.0}},
    },
}


def test_chain_settles_in_the_time_its_pole_takes_to_fall_to_a_thousandth():
    with pwl_sources(dense=True):
        settle = post_window(POLE, 10e-12, DT_S, 1e-6)

    # the output of one pole falls as exp(-t / tau) from its peak, to 1e-3 of
    # it at tau ln(1000); the bins place the peak and the last bin beyond the
    # edge within two bins of that
    assert settle == pytest.approx(TAU_S * math.log(1000), abs=2 * DT_S)


def test_post_window_matches_the_last_bin_above_threshold_with_dense_input():
    chain = named_chain("SantaCruz+Gali52+Termination50")
    capacitance = 10e-12
    with pwl_sources() as sources:
        settle = post_window(chain, capacitance, DT_S, 1e-6)

    # Repeat the final probe with every bin present. Removing zero points
    # shifts the threshold crossing by five bins on ngspice 46.
    bins, _, _ = sources[-1]
    current = np.zeros(bins)
    current[1] = PROBE_CHARGE_C / DT_S
    circuit = planar_circuit("probe", capacitance)
    with pwl_sources(dense=True):
        voltage = solve(chain, ["probe"], DT_S, current, circuit)[0]
    swing = np.abs(voltage[1:] - voltage[0])
    last = np.flatnonzero(swing > SETTLED * swing.max())[-1]
    assert last < len(swing) - 1

    assert math.ceil(settle / DT_S) == last + 1


def test_post_window_cut_by_its_limit_says_so(capsys):
    limit = 30e-9

    settle = post_window(POLE, 10e-12, DT_S, limit)

    assert settle == limit
    line = capsys.readouterr().out.strip()
    assert line.startswith("INFO: readout: the amplifier chain settles in at least ")
    assert line.endswith("ns; the post-window is 30 ns (readout.max_post_window_ns)")
    # at least what the 30 ns window shows: where it fell to 1e-3 of its peak
    # is beyond the window, so the last time beyond the edge is its end
    least = float(line.split("at least ")[1].split(" ns")[0])
    assert least == pytest.approx(30.0, abs=0.2)


def test_post_window_within_its_limit_prints_nothing(capsys):
    post_window(POLE, 10e-12, DT_S, 1e-6)

    assert capsys.readouterr().out == ""


def test_chain_that_does_not_answer_is_an_error():
    dead = {
        "stages": {},
        "load": {
            "ports": {"in": "a"},
            "elements": {"R1": {"between": ["a", "0"], "ohm": 1e-6}},
        },
    }

    with pytest.raises(ValueError, match="does not answer"):
        post_window(dead, 10e-12, DT_S, 1e-6)


def _write(tmp_path, pre_s, post_s):
    bins = 200
    path = tmp_path / "currents.h5"
    current = np.zeros((1, bins))
    current[0, 20:40] = 1e-6
    append_currents(
        path, ["top"], DT_S, EventCurrents(3, -2e-9, current, np.zeros(1), 0.0)
    )
    out = tmp_path / "waveforms.h5"
    write_waveforms(
        path,
        out,
        POLE,
        planar_circuit("top", 10e-12),
        None,
        None,
        pulse_edge=["rising"],
        pre_window_s=pre_s,
        post_window_s=post_s,
    )
    return current[0], read_waveforms(out).events[0]


def _exact(current):
    """Voltage of the pole on the bin centres, exactly, for the current as the
    netlist gives it: no current at half a bin into the run, then the value
    of each bin at its centre, a straight line between them."""
    times = np.concatenate([[DT_S / 2], (np.arange(current.size) + 1.5) * DT_S])
    values = np.concatenate([[0.0], current])
    resistance = 1000.0
    voltage = 0.0
    exact = []
    for k in range(current.size):
        span = times[k + 1] - times[k]
        slope = (values[k + 1] - values[k]) / span
        # the voltage the ramp drives on its own, at the start and the end
        start = resistance * (values[k] - slope * TAU_S)
        end = resistance * (values[k + 1] - slope * TAU_S)
        voltage = end + (voltage - start) * math.exp(-span / TAU_S)
        exact.append(voltage)
    return np.array(exact)


def test_only_the_event_pulse_and_its_ramps_remain_between_quiet_windows(tmp_path):
    with pwl_sources() as sources:
        current, _ = _write(tmp_path, TAU_S, TAU_S)
    ((_, _, line),) = sources
    values = np.fromstring(line.split("PWL(")[1].rstrip(")"), sep=" ")[1::2]
    # Leading zero, the rising ramp, the pulse and the return to zero.
    np.testing.assert_array_equal(values, np.r_[0.0, 0.0, current[current != 0], 0.0])


def test_window_is_lengthened_before_and_after_the_currents(tmp_path):
    current, plain = _write(tmp_path, 0.0, 0.0)
    bins = current.size
    # 1.05 ns is 11 bins of 100 ps, 2.31 ns is 24
    _, padded = _write(tmp_path, 1.05e-9, 2.31e-9)

    n_pre, n_post = 11, 24
    assert plain.voltage.shape == (1, bins)
    assert n_pre + bins + n_post == 235  # 23.5 ns rounds up to 25 ns
    assert padded.voltage.shape == (1, 250)
    assert padded.t0 == pytest.approx(plain.t0 - n_pre * DT_S, abs=1e-15)
    # the circuit is at rest before the current: the level of the first bin
    # holds, and the current's own bins come out as without the lengthening
    assert padded.voltage[0, :n_pre] == pytest.approx(padded.voltage[0, 0], abs=1e-12)
    assert padded.voltage[0, 0] == pytest.approx(0.0, abs=1e-12)
    # both runs give the current's own bins as the exact solution of the
    # pole, within the 1e-4 of the peak that steps of a quarter bin leave
    exact = _exact(current)
    peak = np.max(np.abs(exact))
    assert plain.voltage[0] == pytest.approx(exact, abs=1e-4 * peak)
    assert padded.voltage[0, n_pre : n_pre + bins] == pytest.approx(
        exact, abs=1e-4 * peak
    )
    # after the current the output decays on, from where the window ended
    tail = padded.voltage[0, n_pre + bins :]
    assert tail[0] == pytest.approx(
        plain.voltage[0, -1] * math.exp(-DT_S / TAU_S), rel=0.05
    )
    assert np.all(np.diff(tail) < 0)


def test_the_file_keeps_the_length_of_the_part_before_the_currents(tmp_path):
    _write(tmp_path, 1.05e-9, 0.0)

    # 1.05 ns is 11 bins of 100 ps
    assert read_waveforms(tmp_path / "waveforms.h5").pre_window == pytest.approx(
        11 * DT_S, rel=1e-12
    )
