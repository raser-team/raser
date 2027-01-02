"""The equivalent noise charge the readout writes, against closed forms."""

import dataclasses
import math

import numpy as np
import pytest

from raser.core.current.currents import CurrentsWriter, EventCurrents, append_currents
from raser.core.field.device_circuit import planar_circuit, row_of_electrodes
from raser.core.readout.cable import Cable, read_cable
from raser.core.readout.circuit import chain_at, named_chain, read_chain_texts
from raser.core.readout.job import noise_spectra, write_waveforms
from raser.core.readout.spice import solve
from raser.core.readout.waveforms import read_enc

E_C = 1.602176634e-19
FOUR_KT = 4 * 1.380649e-23 * 300.15
DT_S = 50e-12
PEAKING_S = 30e-9
SERIES_OHM, PARALLEL_OHM, FEEDBACK_F = 500.0, 50e3, 10e-15
LOAD = "* load\n.subckt Load in\nR1 in 0 1MEG noisy=0\n.ends Load\n"


def _chain(order, peaking_s=PEAKING_S):
    """An ideal integrator with a series and a parallel noise resistor and an
    ideal CR-RC^order shaper: h = (t/tp)^n exp(n (1 - t/tp))."""
    farad = peaking_s / order / 1e3
    lines = [
        "* ideal",
        ".subckt Ideal in out",
        f"Rp in 0 {PARALLEL_OHM}",
        f"Rs in g {SERIES_OHM}",
        "E1 a 0 g 0 -1e7",
        f"Cf in a {FEEDBACK_F}",
        f"C0 a b {farad}",
        "R0 b 0 1k noisy=0",
        "E2 s0 0 b 0 1",
    ]
    for k in range(1, order + 1):
        after = "out" if k == order else f"s{k}"
        lines += [
            f"R{k} s{k - 1} p{k} 1k noisy=0",
            f"C{k} p{k} 0 {farad}",
            f"E{k + 2} {after} 0 p{k} 0 1",
        ]
    text = "\n".join([*lines, ".ends Ideal", ""])
    return read_chain_texts([("Ideal", text, "Ideal.cir"), ("Load", LOAD, "Load.cir")])


def _closed_form(order, capacitance_f, neighbours_f=0.0):
    """ENC of _chain: H. Spieler, Semiconductor Detector Systems (2005), eqs
    (1.32) and (1.33), with the noise voltage of the series resistor on the
    parallel one, which they leave out, and with the noise of the amplifiers
    of the neighbours, each through its capacitance (sum of squares)."""
    n = order
    square = math.exp(2 * n) * math.gamma(2 * n + 1) / (2 * n) ** (2 * n + 1)
    slope = (
        math.exp(2 * n)
        * n**2
        * (
            math.gamma(2 * n - 1) / (2 * n) ** (2 * n - 1)
            - 2 * math.gamma(2 * n) / (2 * n) ** (2 * n)
            + math.gamma(2 * n + 1) / (2 * n) ** (2 * n + 1)
        )
    )
    parallel = FOUR_KT / PARALLEL_OHM * (1 + SERIES_OHM / PARALLEL_OHM)
    series = FOUR_KT * SERIES_OHM * ((capacitance_f + FEEDBACK_F) ** 2 + neighbours_f)
    return (
        math.sqrt(parallel * square / 2 * PEAKING_S + series * slope / 2 / PEAKING_S)
        / E_C
    )


def _written(tmp_path, chain, circuit, currents, cable=None, **options):
    source, target = tmp_path / "current.h5", tmp_path / "readout.h5"
    for number, current in enumerate(currents):
        append_currents(
            source,
            list(circuit.sources),
            DT_S,
            EventCurrents(number, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
        )
    write_waveforms(
        source,
        target,
        chain,
        circuit,
        7,
        cable,
        pre_window_s=0.0,
        post_window_s=8 * PEAKING_S,
        **options,
    )
    return read_enc(target)


def _rectangle(width_s, charge_c, bins):
    current = np.zeros((1, bins))
    current[0, : round(width_s / DT_S)] = charge_c / width_s
    return current


@pytest.mark.parametrize("order", [1, 2, 4])
@pytest.mark.parametrize("capacitance_f", [0.5e-12, 5e-12])
def test_enc_of_an_injected_charge_is_that_of_the_closed_form(
    tmp_path, order, capacitance_f
):
    _, _, injection = _written(
        tmp_path,
        _chain(order),
        planar_circuit("top", capacitance_f),
        [_rectangle(DT_S, 1e-15, 4)],
    )

    # the frequencies of the spectrum, 50 a decade, cost up to 0.2 per cent
    assert injection == pytest.approx([_closed_form(order, capacitance_f)], rel=4e-3)


@pytest.mark.parametrize("small_signal", [False, True])
def test_enc_of_a_wide_current_grows_by_the_loss_of_its_peak(tmp_path, small_signal):
    # the output of a rectangle of width T is the mean of h over T; for a
    # CR-RC^4 it peaks at 0.8566 of h when T is the peaking time
    enc, index, injection = _written(
        tmp_path,
        _chain(4),
        planar_circuit("top", 0.5e-12),
        [_rectangle(DT_S, 1e-15, 700), _rectangle(PEAKING_S, 3e-15, 700)],
        small_signal=small_signal,
    )

    assert index.tolist() == [0, 0]
    assert enc[0] == pytest.approx(injection[0], rel=2e-3)
    assert enc[1] == pytest.approx(injection[0] / 0.8566, rel=2e-3)


def test_enc_does_not_depend_on_the_size_or_the_sign_of_the_charge(tmp_path):
    enc, _, _ = _written(
        tmp_path,
        _chain(2),
        planar_circuit("top", 1e-12),
        [_rectangle(5e-9, charge, 200) for charge in (0.1e-15, 10e-15, -1e-15)],
    )

    assert enc == pytest.approx([enc[0]] * 3, rel=1e-6)


def test_enc_of_a_strip_has_the_noise_of_the_amplifiers_of_its_neighbours(tmp_path):
    between_f, back_f = 1.5e-12, 1e-12
    names = ["a", "b", "c"]
    circuit = row_of_electrodes(
        [planar_circuit(name, back_f) for name in names], [between_f]
    )
    current = np.zeros((3, 4))
    current[1, 0] = 1e-15 / DT_S

    enc, index, injection = _written(tmp_path, _chain(4), circuit, [current])

    middle = _closed_form(4, back_f + 2 * between_f, 2 * between_f**2)
    assert index.tolist() == [1]
    assert injection[1] == pytest.approx(middle, rel=4e-3)
    assert enc[0] == pytest.approx(middle, rel=4e-3)
    assert injection[0] == pytest.approx(
        _closed_form(4, back_f + between_f, between_f**2), rel=4e-3
    )


def test_event_without_current_has_no_enc(tmp_path):
    enc, index, injection = _written(
        tmp_path, _chain(2), planar_circuit("top", 1e-12), [np.zeros((1, 10))]
    )

    assert np.isnan(enc).all() and index.tolist() == [-1]
    assert np.isfinite(injection).all()


@pytest.mark.parametrize(
    "before, after, fits", [(0, 0, False), (0, 1, False), (2, 0, False), (0, 2, True)]
)
def test_injection_needs_a_bin_after_the_baseline(tmp_path, before, after, fits):
    source, target = tmp_path / "current.h5", tmp_path / "readout.h5"
    with CurrentsWriter(source, ["top"], DT_S) as writer:
        writer.create()
    write_waveforms(
        source,
        target,
        named_chain("Termination50"),
        planar_circuit("top", 10e-12),
        3,
        None,
        pre_window_s=before * DT_S,
        post_window_s=after * DT_S,
    )

    enc, index, injection = read_enc(target)
    assert enc.size == index.size == 0
    assert math.isfinite(injection[0]) if fits else math.isnan(injection[0])


def test_enc_of_an_output_still_rising_at_the_end_of_the_record(tmp_path):
    # peaks at 100 us, the record is 0.25 us long
    enc, _, injection = _written(
        tmp_path,
        _chain(2, peaking_s=1e-4),
        planar_circuit("top", 1e-12),
        [_rectangle(DT_S, 1e-15, 4)],
    )

    assert np.isfinite(injection).all()
    assert enc[0] == pytest.approx(injection[0], rel=1e-3)


def test_alike_strips_take_signal_and_noise_from_the_same_one(tmp_path):
    chain = named_chain("BroadBandCividec+Termination50")
    row = row_of_electrodes([planar_circuit(name, 5e-12) for name in "abc"], [2e-12])
    grouped = dataclasses.replace(row, alike=(("a", "b", "c"),))
    injections = []
    for name, circuit in (("each", row), ("grouped", grouped)):
        (tmp_path / name).mkdir()
        injections.append(
            _written(tmp_path / name, chain, circuit, [np.zeros((3, 4))])[2]
        )

    each, shared = injections
    assert each[0] != pytest.approx(each[1], rel=0.01)
    assert shared == pytest.approx([each[1]] * 3, rel=1e-9)


def test_alike_outputs_behind_unequal_cables_each_have_their_own_enc(tmp_path):
    row = row_of_electrodes([planar_circuit(name, 5e-12) for name in "ab"], [1e-12])
    currents = np.zeros((2, 2, 4))
    currents[[0, 1], [0, 1], 0] = 1e-15 / DT_S

    enc, index, injection = _written(
        tmp_path,
        named_chain("BroadBandCividec+Termination50"),
        dataclasses.replace(row, alike=(("a", "b"),)),
        currents,
        cable=Cable(read_cable("Belden8259"), {"a": 30.0, "b": 0.1}),
    )

    assert index.tolist() == [0, 1]
    assert injection[0] != pytest.approx(injection[1], rel=0.05)
    assert enc == pytest.approx(injection, rel=1e-3)


def test_output_that_no_charge_moves_has_no_enc(tmp_path):
    # no gain, and an output with noise of its own
    dead = (
        "* dead\n.subckt Dead in out\nR1 in 0 50\nE1 a 0 in 0 0\n"
        "R2 a out 50\n.ends Dead\n"
    )
    chain = read_chain_texts([("Dead", dead, "Dead.cir"), ("Load", LOAD, "Load.cir")])

    enc, index, injection = _written(
        tmp_path, chain, planar_circuit("top", 1e-12), [_rectangle(DT_S, 1e-15, 4)]
    )

    assert np.isnan(enc).all() and index.tolist() == [-1]
    assert np.isnan(injection).all()


@pytest.mark.parametrize(
    ("capacitance_f", "enc_e"),
    [(3.5e-12, 563), (6e-12, 742)],
)
def test_abcstar_has_the_noise_that_sets_rn_and_rp(tmp_path, capacitance_f, enc_e):
    """K.J.R. Cormier et al., JINST 16 (2021) P07061, figure 20."""
    _, _, injection = _written(
        tmp_path,
        named_chain("ABCStar+Termination50"),
        planar_circuit("top", capacitance_f),
        [_rectangle(DT_S, 1e-15, 4)],
    )

    assert injection == pytest.approx([enc_e], rel=0.005)


def test_abcstar_has_the_printed_gain_and_peaking_time():
    current = np.zeros((1, 2000))
    current[0, 1] = 1e-15 / DT_S

    (voltage,) = solve(
        named_chain("ABCStar+Termination50"),
        ["top"],
        DT_S,
        current,
        planar_circuit("top", 3.5e-12),
    )

    swing = voltage - voltage[0]
    peak = np.abs(swing).argmax()
    assert swing[peak] == pytest.approx(85e-3, rel=0.01)
    assert (peak - 1) * DT_S == pytest.approx(22e-9, rel=0.02)


def test_abcstar_reference_temperature_keeps_the_same_spectrum():
    chain = named_chain("ABCStar+Termination50")
    circuit = planar_circuit("top", 3.5e-12)
    _, original = noise_spectra(chain, circuit, 1e3, 0.5 / DT_S)
    _, explicit = noise_spectra(chain_at(chain, 300.15), circuit, 1e3, 0.5 / DT_S)
    np.testing.assert_array_equal(explicit, original)


@pytest.mark.parametrize("kelvin", [243.15, 303.15])
def test_enc_follows_the_square_root_of_the_amplifier_temperature(tmp_path, kelvin):
    chain = _chain(2)
    _, _, injection = _written(
        tmp_path,
        chain_at(chain, kelvin),
        planar_circuit("top", 5e-12),
        [_rectangle(DT_S, 1e-15, 4)],
    )

    expected = _closed_form(2, 5e-12) * math.sqrt(kelvin / 300.15)
    assert injection == pytest.approx([expected], rel=4e-3)
    assert chain == _chain(2)


def test_the_device_and_the_amplifier_have_a_temperature_each():
    # 50 Ohm of the device beside the 50 Ohm load, both across the output: at
    # 1 kHz, where no capacitance matters, k 50 Ohm (T_device + T_amplifier)
    circuit = planar_circuit(
        "top", 10e-12, bias_resistance_ohm=50, temperature_k=293.15
    )

    _, density = noise_spectra(
        chain_at(named_chain("Termination50"), 243.15), circuit, 1e3, 1e4
    )

    square = 1.380649e-23 * 50 * (293.15 + 243.15)
    assert density[0, 0] == pytest.approx(math.sqrt(square), rel=1e-6, abs=0)


def test_amplifier_temperature_adds_to_the_offset_of_a_resistor_and_spares_the_noiseless():
    text = ".subckt Load in\nR1 in a 50 dtemp=10\nR2 a 0 1k noisy=0\n.ends Load\n"
    chain = read_chain_texts([("Load", text, "Load.cir")])

    elements = chain_at(chain, 310.15)["load"]["elements"]

    assert elements["R1"]["dtemp"] == pytest.approx(20)
    assert elements["R2"] == chain["load"]["elements"]["R2"]


@pytest.mark.parametrize("offset", ["-250", "-243.15", "1e999"])
def test_invalid_resistor_temperature_is_refused_before_solving(offset):
    text = f".subckt Load in\nR1 in 0 50 dtemp={offset}\n.ends Load\n"
    chain = read_chain_texts([("Load", text, "Load.cir")])

    with pytest.raises(ValueError, match=r"temperature in K of load\.R1"):
        chain_at(chain, 243.15)


def test_negative_temperature_offset_keeps_the_noise_at_the_effective_temperature():
    text = ".subckt Load in\nR1 in 0 50 dtemp=-242\n.ends Load\n"
    chain = read_chain_texts([("Load", text, "Load.cir")])
    circuit = planar_circuit("top", 3.5e-12)

    _, density = noise_spectra(chain_at(chain, 243.15), circuit, 1e3, 1e4)

    assert density[0, 0] == pytest.approx(
        math.sqrt(4 * 1.380649e-23 * 1.15 * 50), rel=1e-6, abs=0
    )


def test_amplifier_temperature_is_refused_for_a_stage_with_device_models():
    chain = named_chain("SantaCruz+Termination50")
    assert chain_at(chain, 243.15, from_device=True) == named_chain(
        "SantaCruz+Termination50"
    )
    with pytest.raises(ValueError, match="the stage SantaCruz has device models"):
        chain_at(chain, 243.15)


def test_temperature_rejects_an_instance_even_without_an_external_model():
    text = ".subckt Load in\nX1 in 0 ext\n.ends Load\n"
    chain = read_chain_texts([("Load", text, "Load.cir")])

    assert chain_at(chain, 243.15, from_device=True) == chain
    with pytest.raises(ValueError, match="the stage load has device models"):
        chain_at(chain, 300.15)


@pytest.mark.parametrize("line", ["R2 top_pad 0 50", "D1 top_pad 0 md"])
def test_amplifier_temperature_is_refused_where_an_element_would_miss_it(line):
    # a line outside the subcircuit stands in the netlist as it is written
    text = f"{line}\n.subckt Load in\nR1 in 0 50\n.ends Load\n"
    chain = read_chain_texts([("Load", text, "Load.cir")])

    assert chain_at(chain, 243.15, from_device=True) == chain
    with pytest.raises(
        ValueError, match="the stage load has .* outside its subcircuit"
    ):
        chain_at(chain, 243.15)
