import numpy as np
import pytest
from readout_pwl import pwl_sources

from raser.core.readout.draw_chain import impulse_response
from raser.core.readout.draw_chain import impulse_responses

pytestmark = pytest.mark.ngspice


def test_a_50_ohm_load_shows_the_charge_of_the_first_bin_as_its_current():
    # 1 fC in 10 ps is 0.1 mA, and 50 Ohm is 5 mV; the capacitance of the
    # bare input, 0.001 pF on 50 Ohm, lets it out after 0.05 ps
    voltage = impulse_response("Termination50", 0.001)

    assert voltage[0] == pytest.approx(5e-3, rel=0.02, abs=0)
    assert np.all(np.abs(voltage[2:]) < 0.01 * abs(voltage[0]))


def test_a_device_on_the_input_lowers_the_peak_and_puts_it_later():
    bare = impulse_response("SantaCruz+Gali52+Termination50", 0.001)
    loaded = impulse_response("SantaCruz+Gali52+Termination50", 3.44)

    assert np.abs(loaded).max() < np.abs(bare).max()
    assert np.abs(loaded).argmax() > np.abs(bare).argmax()


def test_a_device_of_no_capacitance_keeps_the_bare_curve_alone(tmp_path):
    paths = impulse_responses(
        "Termination50", tmp_path, device="X", capacitance_pf=None
    )

    assert paths == [
        tmp_path / "impulse_response.png",
        tmp_path / "impulse_response_X.png",
    ]
    assert all(path.is_file() for path in paths)
    assert all(path.with_suffix(".pdf").is_file() for path in paths)


def test_impulse_response_netlist_pwl_is_symmetric_triangle_of_1_fc():
    with pwl_sources() as sources:
        impulse_response("Termination50", 0.001, dt=10e-12, bins=6, charge=1e-15)

    ((_, _, line),) = sources
    assert line == (
        "I1 0 top_pad PWL(5e-12 0 1.5e-11 0.0001 2.5e-11 0 "
        "3.5e-11 0 4.5e-11 0 5.5e-11 0 6.5e-11 0)"
    )
    pwl_body = line.split("PWL(", 1)[1].rstrip(")")
    numbers = np.fromstring(pwl_body, sep=" ").reshape(-1, 2)
    area = float(
        np.sum(0.5 * (numbers[:-1, 1] + numbers[1:, 1]) * np.diff(numbers[:, 0]))
    )
    assert area == pytest.approx(1e-15, rel=1e-12, abs=0)
