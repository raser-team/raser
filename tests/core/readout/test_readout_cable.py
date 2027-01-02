import dataclasses
import math
import subprocess

import numpy as np
import pytest
from scipy.constants import Boltzmann
from scipy.integrate import quad
from scipy.optimize import brentq
from scipy.special import erf

from raser.core.current.currents import EventCurrents, append_currents
from raser.core.field.device_circuit import CIRCUIT_TEMPERATURE_C, DeviceCircuit
from raser.core.readout import cable as cable_mod
from raser.core.readout import draw_chain, job, linear_mna, pulse_edge, spice, window
from raser.core.readout.cable import (
    SPEED_OF_LIGHT,
    Cable,
    attenuation_db_per_m,
    cable_of,
    read_cable,
    through_cable,
    transfer_factor,
)
from raser.core.readout.circuit import (
    afe_element_value,
    amplifier_overrides,
    named_chain,
    read_subcircuit_text,
    set_afe_element_value,
)
from raser.core.readout.job import LOWEST_NOISE_HZ, noise_spectra, write_waveforms
from raser.core.readout.spectral_noise import noise_from_spectrum
from raser.core.readout.spice import solve
from raser.core.readout.waveforms import (
    EventWaveforms,
    append_waveforms,
    read_noise_spectra,
    read_waveforms,
)

BELDEN = read_cable("Belden8259")
# one metre of Belden 8259: 1 / (c * 0.66)
ONE_METRE_S = 1.0 / (SPEED_OF_LIGHT * 0.66)
DT_S = 5e-12
# a wire and a 50 Ohm load behind a device that is a current source on 50 Ohm
WIRE = {
    "ports": {"in": "a", "out": "b"},
    "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
}
LOAD = {
    "ports": {"in": "a"},
    "elements": {"R1": {"between": ["a", "0"], "ohm": 50.0}},
}
CHAIN = {"stages": {"wire": WIRE}, "load": LOAD}
SOURCE_ON_50_OHM = DeviceCircuit(
    lines=("R1 pad 0 50",), sources={"top": ("pad", "0")}, outputs={"top": "pad"}
)


def _crossing(times, voltage, level):
    """Time the voltage first reaches the level, by a line between bins."""
    after = int(np.argmax(voltage >= level))
    before = after - 1
    fraction = (level - voltage[before]) / (voltage[after] - voltage[before])
    return times[before] + fraction * (times[after] - times[before])


def test_loss_coefficients_of_the_data_sheet_give_back_400_mhz():
    # the data sheet has 0.407 dB/m at 400 MHz; the two points it is solved
    # from are 100 MHz and 1000 MHz, and the model between them is a fit
    assert BELDEN.skin == pytest.approx(1.72e-6, rel=1e-3)
    assert BELDEN.dielectric == pytest.approx(3.17e-11, rel=1e-3)
    assert attenuation_db_per_m(BELDEN, 400e6) == pytest.approx(0.409, abs=0.001)
    assert attenuation_db_per_m(BELDEN, 400e6) == pytest.approx(0.407, abs=0.003)
    # the points themselves are exact
    assert attenuation_db_per_m(BELDEN, 100e6) == pytest.approx(0.177, abs=1e-9)
    assert attenuation_db_per_m(BELDEN, 1000e6) == pytest.approx(0.748, abs=1e-9)
    # and the transfer factor loses that many dB in a metre
    modulus = abs(transfer_factor(BELDEN, 1.0, 400e6))
    assert -20 * math.log10(modulus) == pytest.approx(0.409, abs=0.001)


def _matched_pad_at_one_ghz():
    # Independent one-frequency reference: a symmetric resistive T pad
    # with the specified insertion loss, matched on both sides. Phase
    # cannot change these powers.
    z = BELDEN.impedance_ohm
    gain = 10 ** (-0.748 / 20)  # 1 m, Belden 8259 data sheet at 1 GHz
    arm = z * (1 - gain) / (1 + gain)
    shunt = 2 * z * gain / (1 - gain**2)
    return [f"R1 in b {arm}", f"R2 b 0 {shunt}", f"R3 b out {arm}"]


def test_matched_cable_noise_at_one_ghz(tmp_path, record_property):
    # Keep every resistor when isolating the noise of one group.
    z = BELDEN.impedance_ohm
    groups = {
        "source": [f"Rsource in 0 {z}"],
        "line": _matched_pad_at_one_ghz(),
        "load": [f"Rload out 0 {z}"],
    }

    def density(only=None):
        lines = [
            row if only is None or group == only else row + " noisy=0"
            for group, rows in groups.items()
            for row in rows
        ]
        circuit = linear_mna.assemble(lines, ["out"])
        assert circuit is not None
        return circuit.spectrum(np.array([1e9]), [0])[0, 0] ** 2

    # One matched resistor alone contributes kT Z [V^2/Hz] at the load.
    unit = Boltzmann * (CIRCUIT_TEMPERATURE_C + 273.15) * z
    power = abs(transfer_factor(BELDEN, 1.0, 1e9)) ** 2
    for group, expected in (("source", power), ("line", 1 - power), ("load", 1)):
        ratio = density(group) / unit
        assert ratio == pytest.approx(expected)
        record_property(f"{group}_over_kTZ", ratio)
    equilibrium = density()
    assert equilibrium / unit == pytest.approx(2)

    # Compare with the existing terminal-cable setting, which applies
    # loss to the complete noise spectrum stored for noise-only events.
    currents = tmp_path / "currents.h5"
    out = tmp_path / "readout.h5"
    event = EventCurrents(7, 0.0, np.zeros((1, 10)), np.zeros(1), 0.0)
    append_currents(currents, ["top"], DT_S, event)
    write_waveforms(
        currents,
        out,
        {"stages": {}, "load": LOAD},
        SOURCE_ON_50_OHM,
        5,
        Cable(BELDEN, {"top": 1.0}),
        pulse_edge=["falling"],
        pre_window_s=0.0,
        post_window_s=0.0,
    )
    frequencies, spectra = read_noise_spectra(out)
    (at_ghz,) = np.flatnonzero(np.isclose(frequencies, 1e9))
    legacy_ratio = spectra[0, at_ghz] / math.sqrt(equilibrium)
    assert legacy_ratio == pytest.approx(math.sqrt(power))
    record_property("legacy_asd_over_equilibrium", legacy_ratio)


def test_matched_pad_before_and_after_gali52(record_property):
    # The Gali52 model has matched, unilateral ports. In front, the pad
    # presents the same thermal source. Behind, it attenuates the excess
    # output noise above the equilibrium of the two matched terminations.
    rows = [".subckt pad in out", *_matched_pad_at_one_ghz(), ".ends pad"]
    pad = {"pad": read_subcircuit_text("pad", "\n".join(rows))}
    chain = named_chain("Gali52+Termination50")
    amp = chain["stages"]

    def power(stages):
        f, spectra = noise_spectra(
            {**chain, "stages": stages}, SOURCE_ON_50_OHM, 1e9, 1e10
        )
        assert f[0] == pytest.approx(1e9)
        return spectra[0, 0] ** 2

    reference = power(amp)
    before = power({**pad, **amp})
    after = power({**amp, **pad})
    thermal = 2 * Boltzmann * (CIRCUIT_TEMPERATURE_C + 273.15) * 50
    assert reference > thermal
    assert before / reference == pytest.approx(1)
    gain = abs(transfer_factor(BELDEN, 1.0, 1e9)) ** 2
    assert (after - thermal) / (reference - thermal) == pytest.approx(gain)
    record_property("pre_amp_asd_ratio", math.sqrt(before / reference))
    record_property("post_amp_asd_ratio", math.sqrt(after / reference))


def test_inline_noise_follows_position_and_matches_the_passive_reference(
    record_property,
):
    chain = named_chain("Gali52+Termination50")
    amp = chain["stages"]
    section = {"cable": Cable(BELDEN, {"top": 1.0})}
    pad = {
        "pad": read_subcircuit_text(
            "pad",
            "\n".join([".subckt pad in out", *_matched_pad_at_one_ghz(), ".ends pad"]),
        )
    }

    def psd(stages):
        f, asd = noise_spectra({**chain, "stages": stages}, SOURCE_ON_50_OHM, 1e9, 2e9)
        return f, asd[0] ** 2

    f, bare = psd(amp)
    _, thermal = psd(section)
    np.testing.assert_allclose(thermal, 2 * Boltzmann * 300.15 * 50, rtol=1e-10)
    _, before = psd({**section, **amp})
    _, after = psd({**amp, **section})
    np.testing.assert_allclose(before, bare, rtol=1e-10)
    np.testing.assert_allclose(
        after,
        thermal + abs(transfer_factor(BELDEN, 1.0, f)) ** 2 * (bare - thermal),
        rtol=1e-10,
    )
    assert after[0] / psd({**amp, **pad})[1][0] == pytest.approx(1)
    record_property("inline_matched_asd_V_per_sqrt_Hz", math.sqrt(thermal[0]))
    record_property("inline_pre_amp_asd_ratio", math.sqrt(before[0] / bare[0]))
    record_property("inline_post_amp_asd_ratio", math.sqrt(after[0] / bare[0]))
    split = {
        "cable": Cable(BELDEN, {"top": 0.3}),
        "cable_2": Cable(BELDEN, {"top": 0.7}),
    }
    np.testing.assert_allclose(psd({**amp, **split})[1], after, rtol=1e-10)
    zero = {"cable": Cable(BELDEN, {"top": 0.0})}
    np.testing.assert_array_equal(psd({**amp, **zero})[1], bare)


@pytest.mark.parametrize("channels", [1, 32])
def test_inline_line_noise_with_quiet_ends_and_reflections(channels):
    # Quiet mismatched ends isolate emission in each direction and all returns.
    names = [f"p{k}" for k in range(channels)]
    source = DeviceCircuit(
        tuple(f"Rs{k} {n} 0 100 noisy=0" for k, n in enumerate(names)),
        {n: (n, "0") for n in names},
        {n: n for n in names},
    )
    load = read_subcircuit_text("load", ".subckt load in\nR in 0 25 noisy=0\n.ends")
    chain = {
        "stages": {"cable": Cable(BELDEN, dict.fromkeys(names, 1.0))},
        "load": load,
    }
    f, asd = noise_spectra(chain, source, 1e6, 1e10)
    p = transfer_factor(BELDEN, 1, f) * np.exp(-2j * np.pi * f * ONE_METRE_S)
    source_r, load_r = 1 / 3, -1 / 3
    expected = Boltzmann * 300.15 * 50 * (1 - abs(p) ** 2)
    expected *= (1 + load_r) ** 2 * (1 + abs(source_r * p) ** 2)
    expected /= abs(1 - source_r * load_r * p**2) ** 2
    np.testing.assert_allclose(asd**2, np.broadcast_to(expected, asd.shape), rtol=1e-9)


def test_inline_element_overrides_reject_cable_as_a_spice_stage():
    name = "cable+Gali52+Termination50"
    chain = named_chain(
        {"name": name, "cable": {"name": "Belden8259", "length_m": 1.0}},
        outputs=["top"],
    )
    with pytest.raises(ValueError, match="cable.Rin"):
        afe_element_value(chain, ("cable", "Rin"))
    with pytest.raises(ValueError, match="cable.Rin"):
        set_afe_element_value(chain, ("cable", "Rin"), 20)
    with pytest.raises(ValueError, match="cable.Rin"):
        amplifier_overrides(chain, name, {"readout.amplifier.cable.Rin": 20})
    with pytest.raises(ValueError, match="stages Gali52, Termination50"):
        afe_element_value(chain, ("missing", "Rin"), amplifier_name=name)
    assert afe_element_value(chain, ("Gali52", "Rin")) == 50


def test_inline_loss_tags_use_spice_case_and_require_passive_values():
    lines = ["Rs a 0 50 noisy=0", "T1 a 0 b 0 Z0=50 TD=1n", "Rl b 0 50 noisy=0"]
    circuit = linear_mna.assemble(lines, ["b"], line_losses={"T1": (0.0, 1e-10)})
    assert circuit is not None
    voltage = circuit.spectrum(np.array([1e9]), [0])[0, 0]
    lower = linear_mna.assemble(lines, ["b"], line_losses={"t1": (0.0, 1e-10)})
    assert lower is not None
    assert voltage == lower.spectrum(np.array([1e9]), [0])[0, 0]
    np.testing.assert_array_max_ulp(
        voltage**2, Boltzmann * 300.15 * 50 * -math.expm1(-0.2)
    )
    for bad in ({"t1": (0, -1.0)}, {"t1": (np.nan, 0)}, {"typo": (0, 1e-10)}):
        with pytest.raises(ValueError, match="loss"):
            linear_mna.assemble(lines, ["b"], line_losses=bad)


@pytest.mark.ngspice
def test_inline_noise_netlist_replaces_previous_table(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".spiceinit").write_text("set appendwrite\n")
    raw = tmp_path / "noise"
    raw.write_text("0 0\n")
    chain = {"stages": {"cable": Cable(BELDEN, {"top": 1.0})}, "load": LOAD}
    deck = spice.write_noise_netlist(chain, SOURCE_ON_50_OHM, 1e9, 2e9, {"top": raw})
    netlist = tmp_path / "noise.cir"
    netlist.write_text(deck, encoding="utf-8")
    subprocess.run(
        [spice._ngspice(), "-b", str(netlist)], check=True, capture_output=True
    )
    f, asd = noise_spectra(chain, SOURCE_ON_50_OHM, 1e9, 2e9)
    actual = np.loadtxt(raw)
    np.testing.assert_allclose(actual[:, 0], f, rtol=1e-10)
    np.testing.assert_allclose(actual[:, 1], asd[0], rtol=2e-5, atol=0)


@pytest.mark.ngspice
def test_inline_ngspice_matches_mna_with_unequal_reflections(monkeypatch):
    source = DeviceCircuit(
        ("Rs pad 0 100 noisy=0",), {"top": ("pad", "0")}, {"top": "pad"}
    )
    load = read_subcircuit_text("load", ".subckt load in\nR in 0 25 noisy=0\n.ends")
    chain = {"stages": {"cable": Cable(BELDEN, {"top": 1.0})}, "load": load}
    expected_f, expected_asd = noise_spectra(chain, source, 1e9, 2e9)
    monkeypatch.setattr(linear_mna, "assemble", lambda *args, **kwargs: None)
    f, asd = noise_spectra(chain, source, 1e9, 2e9)
    np.testing.assert_allclose(f, expected_f, rtol=1e-10)
    np.testing.assert_allclose(asd, expected_asd, rtol=2e-5, atol=0)


@pytest.mark.ngspice
def test_inline_ngspice_two_outputs_and_two_sections(monkeypatch):
    source = DeviceCircuit(
        ("Ra a 0 100", "Rb b 0 100", "Cab a b 1p"),
        {"left": ("a", "0"), "right": ("b", "0")},
        {"left": "a", "right": "b"},
        alike=(("left", "right"),),
    )
    chain = named_chain(
        {
            "name": "cable+Gali52+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": {"left": 0.3, "right": 0.0}},
            "cable_2": {"name": "Belden8259", "length_m": {"left": 0.7, "right": 1.5}},
        },
        outputs=source.outputs,
    )
    expected_f, expected_asd = noise_spectra(chain, source, 1e3, 1e11)
    assert not np.allclose(expected_asd[0], expected_asd[1], atol=0)
    monkeypatch.setattr(linear_mna, "assemble", lambda *args, **kwargs: None)
    f, asd = noise_spectra(chain, source, 1e3, 1e11)
    np.testing.assert_allclose(f, expected_f, rtol=1e-10)
    np.testing.assert_allclose(asd, expected_asd, rtol=2e-5, atol=0)


@pytest.mark.ngspice
def test_inline_ngspice_large_attenuation_keeps_matched_thermal_noise(monkeypatch):
    # Numerical stress test far above the data-sheet anchors. Quiet matched
    # ends isolate the cable's own thermal noise as transmission vanishes.
    quiet = dataclasses.replace(SOURCE_ON_50_OHM, lines=("Rs pad 0 50 noisy=0",))
    load = read_subcircuit_text("load", ".subckt load in\nR in 0 50 noisy=0\n.ends")
    chain = {"stages": {"cable": Cable(BELDEN, {"top": 200.0})}, "load": load}
    monkeypatch.setattr(linear_mna, "assemble", lambda *args, **kwargs: None)
    f, asd = noise_spectra(chain, quiet, 1e10, 1e11)
    lost = 1 - abs(transfer_factor(BELDEN, 200.0, f)) ** 2
    np.testing.assert_allclose(
        asd[0] ** 2, Boltzmann * 300.15 * 50 * lost, rtol=2e-5, atol=0
    )
    chain["stages"]["cable"] = Cable(BELDEN, {"top": 300.0})
    with pytest.raises(ValueError, match="underflows"):
        noise_spectra(chain, quiet, 1e10, 1e11)


@pytest.mark.ngspice
def test_inline_ngspice_refuses_partial_frequency_grid(monkeypatch):
    chain = named_chain("SantaCruz+Termination50")
    chain["stages"]["cable"] = Cable(BELDEN, {"top": 1.0})
    monkeypatch.setattr(np, "loadtxt", lambda *args, **kwargs: np.array([[1e9, 1e-9]]))
    with pytest.raises(RuntimeError, match="Incomplete ngspice frequency grid"):
        noise_spectra(chain, SOURCE_ON_50_OHM, 1e9, 1.3e9)


@pytest.mark.ngspice
def test_inline_noise_at_the_output_of_santa_cruz():
    chain = named_chain("SantaCruz+Gali52+Termination50")
    f, bare = noise_spectra(chain, SOURCE_ON_50_OHM, 1e9, 1.3e9)
    chain["stages"]["cable"] = Cable(BELDEN, {"top": 1.0})
    actual, asd = noise_spectra(chain, SOURCE_ON_50_OHM, 1e9, 1.3e9)
    np.testing.assert_allclose(actual, f, rtol=1e-7)
    thermal = 2 * Boltzmann * 300.15 * 50
    expected = thermal + abs(transfer_factor(BELDEN, 1.0, f)) ** 2 * (bare**2 - thermal)
    np.testing.assert_allclose(asd**2, expected, rtol=2e-5, atol=0)


@pytest.mark.parametrize("channels", [2, 32])
def test_inline_unequal_lengths_with_nominally_alike_outputs(channels):
    # The larger row exercises the sparse adjoint and multiple RHS batches.
    names = tuple(f"p{k}" for k in range(channels))
    sources = DeviceCircuit(
        tuple(f"Rs{k} {n} 0 50 noisy=0" for k, n in enumerate(names)),
        {n: (n, "0") for n in names},
        {n: n for n in names},
        alike=(names,),
    )
    load = read_subcircuit_text("load", ".subckt load in\nR in 0 50 noisy=0\n.ends")
    lengths = dict(zip(names, np.arange(channels, dtype=float), strict=True))
    inline = {"stages": {"cable": Cable(BELDEN, lengths)}, "load": load}
    f, asd = noise_spectra(inline, sources, 1e6, 1e9)
    for row, length in zip(asd, lengths.values(), strict=True):
        lost = 1 - abs(transfer_factor(BELDEN, length, f)) ** 2
        np.testing.assert_allclose(
            row**2, Boltzmann * 300.15 * 50 * lost, rtol=1e-9, atol=0
        )


@pytest.mark.parametrize("length", [None, -1.0, True, np.inf, np.nan])
def test_inline_cable_invalid_length(length):
    chain = {"stages": {"cable": Cable(BELDEN, {"top": length})}, "load": LOAD}
    with pytest.raises(ValueError, match="length"):
        noise_spectra(chain, SOURCE_ON_50_OHM, 1e3, 1e9)


def test_inline_cable_rejects_nonpassive_single_netlist_and_terminal_combination(
    tmp_path,
):
    bad = dataclasses.replace(BELDEN, dielectric=-1e-12)
    chain: dict = {"stages": {"cable": Cable(bad, {"top": 1.0})}, "load": LOAD}
    with pytest.raises(ValueError, match="passive"):
        noise_spectra(chain, SOURCE_ON_50_OHM, 1e3, 1e9)
    with pytest.raises(ValueError, match="passive"):
        solve(chain, ["top"], DT_S, np.ones(8), SOURCE_ON_50_OHM)

    chain["stages"]["cable"] = Cable(BELDEN, {"top": 1.0})
    with pytest.raises(ValueError, match="single transient netlist"):
        spice.write_netlist(
            chain, ["top"], DT_S, np.ones(8), SOURCE_ON_50_OHM, tmp_path / "raw"
        )
    terminal = Cable(BELDEN, {"top": 0.5})
    with pytest.raises(ValueError, match="cannot be combined"):
        solve(chain, ["top"], DT_S, np.ones(8), SOURCE_ON_50_OHM, terminal)

    currents = tmp_path / "currents.h5"
    _pulse_events(currents, 16)
    saved = tmp_path / "readout.h5"
    saved.write_bytes(b"untouched")
    with pytest.raises(ValueError, match=r"[Cc]annot.*combin"):
        write_waveforms(
            currents,
            saved,
            chain,
            SOURCE_ON_50_OHM,
            5,
            terminal,
            pre_window_s=0.0,
            post_window_s=0.0,
        )
    assert saved.read_bytes() == b"untouched"

    for lengths in ({}, {"top": 0.0, "missing": 1.0}):
        chain["stages"]["cable"] = Cable(BELDEN, lengths)
        with pytest.raises(ValueError, match="exactly"):
            noise_spectra(chain, SOURCE_ON_50_OHM, 1e3, 1e9)
        with pytest.raises(ValueError, match="exactly"):
            solve(chain, ["top"], DT_S, np.ones(8), SOURCE_ON_50_OHM)


@pytest.mark.parametrize("small_signal", [False, True])
def test_inline_matched_lossy_cable_matches_terminal_through_cable(
    tmp_path, small_signal
):
    currents = tmp_path / "currents.h5"
    _pulse_events(currents, 1000)
    bare = named_chain("Gali52+Termination50")
    inline = named_chain(
        {
            "name": "Gali52+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": 1.0},
        },
        outputs=["top"],
    )
    term_out = tmp_path / "terminal.h5"
    inl_out = tmp_path / "inline.h5"
    write_waveforms(
        currents,
        term_out,
        bare,
        SOURCE_ON_50_OHM,
        None,
        Cable(BELDEN, {"top": 1.0}),
        pulse_edge=["falling"],
        pre_window_s=0.0,
        post_window_s=0.0,
        small_signal=small_signal,
    )
    write_waveforms(
        currents,
        inl_out,
        inline,
        SOURCE_ON_50_OHM,
        None,
        None,
        pulse_edge=["falling"],
        pre_window_s=0.0,
        post_window_s=0.0,
        small_signal=small_signal,
    )
    term_v = read_waveforms(term_out).events[0].voltage[0]
    inl_v = read_waveforms(inl_out).events[0].voltage[0]
    assert inl_v.shape == term_v.shape
    peak = float(np.max(np.abs(term_v)))
    assert peak > 0
    np.testing.assert_allclose(inl_v, term_v, rtol=0, atol=2e-3 * peak)

    # With thermal noise enabled, inline cable uses the exact inline noise spectrum
    # (including cable thermal emission rather than scaling total noise by |H|).
    noisy_out = tmp_path / "inline_noisy.h5"
    write_waveforms(
        currents,
        noisy_out,
        inline,
        SOURCE_ON_50_OHM,
        11,
        None,
        pulse_edge=["falling"],
        pre_window_s=0.0,
        post_window_s=0.0,
        small_signal=small_signal,
    )
    noisy_v = read_waveforms(noisy_out).events[0].voltage[0]
    freqs, spectra = noise_spectra(
        inline, SOURCE_ON_50_OHM, LOWEST_NOISE_HZ, 0.5 / DT_S
    )
    expected_noise = noise_from_spectrum(
        freqs, spectra[0], len(noisy_v), DT_S, np.random.default_rng([11, 7, 0])
    )
    np.testing.assert_allclose(noisy_v - inl_v, expected_noise, rtol=0, atol=1e-12)


def test_inline_mismatched_lossy_cable_matches_frequency_domain_reflections():
    # 100 Ohm source -> 0.5 m lossy Belden8259 (Z0=50 Ohm, tau~2.53 ns) -> 25 Ohm load.
    # Gamma_s = +1/3, Gamma_L = -1/3; multiple bounces carry extra p(f)^2 loss & delay.
    source = DeviceCircuit(
        ("Rs pad 0 100 noisy=0",), {"top": ("pad", "0")}, {"top": "pad"}
    )
    load = read_subcircuit_text("load", ".subckt load in\nR in 0 25 noisy=0\n.ends")
    length_m = 0.5
    chain = {"stages": {"cable": Cable(BELDEN, {"top": length_m})}, "load": load}
    dt, bins = 10e-12, 2500
    times = (np.arange(bins) + 0.5) * dt
    t0, sigma = 1.0e-9, 100e-12
    current = 1e-6 * np.exp(-0.5 * ((times - t0) / sigma) ** 2)

    solved = solve(chain, ["top"], dt, [current], source)[0]

    nfft = 1 << (4 * bins).bit_length()
    freqs = np.fft.rfftfreq(nfft, d=dt)
    delay = length_m / BELDEN.velocity
    p = transfer_factor(BELDEN, length_m, freqs) * np.exp(-2j * np.pi * freqs * delay)
    rs, z0, rl = 100.0, BELDEN.impedance_ohm, 25.0
    gs, gl = (rs - z0) / (rs + z0), (rl - z0) / (rl + z0)
    z_trans = -(rs * z0 / (rs + z0)) * (1 + gl) * p / (1 - gs * gl * p**2)
    expected = np.fft.irfft(np.fft.rfft(current, n=nfft) * z_trans, n=nfft)[:bins]

    peak = float(np.max(np.abs(expected)))
    np.testing.assert_allclose(solved, expected, rtol=0, atol=5e-4 * peak)
    # Verify the first reflection at t0 + 3*delay is actually present and inverted (gs*gl < 0).
    bounce_idx = int(round((t0 + 3 * delay) / dt))
    assert solved[bounce_idx] > 0.05 * peak


def test_inline_lossy_cable_preserves_dc_bias_in_transient():
    biased = dataclasses.replace(
        SOURCE_ON_50_OHM, lines=("Vbias vcc 0 1", "Rs vcc pad 50")
    )
    chain = {"stages": {"cable": Cable(BELDEN, {"top": 0.5})}, "load": LOAD}
    dt, bins = 10e-12, 1000
    zeros = np.zeros((1, bins))
    np.testing.assert_allclose(
        solve(chain, ["top"], dt, zeros, biased)[0], 0.5, rtol=1e-12
    )
    times = (np.arange(bins) + 0.5) * dt
    pulse = np.where(times > 1e-9, 1e-5 * np.exp(-(times - 1e-9) / 0.5e-9), 0.0)
    out = solve(chain, ["top"], dt, [pulse], biased)[0]
    assert out[0] == pytest.approx(0.5, abs=1e-6)
    unbiased_out = solve(chain, ["top"], dt, [pulse], SOURCE_ON_50_OHM)[0]
    np.testing.assert_allclose(out - 0.5, unbiased_out, rtol=0, atol=1e-12)


def test_inline_two_sections_and_unequal_outputs_transient():
    # Two consecutive lossy sections equal one combined section of total length.
    dt, bins = 10e-12, 1500
    times = (np.arange(bins) + 0.5) * dt
    pulse = 1e-6 * np.exp(-0.5 * ((times - 1e-9) / 80e-12) ** 2)
    single = named_chain(
        {
            "name": "Gali52+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": 1.0},
        },
        outputs=["top"],
    )
    split = named_chain(
        {
            "name": "Gali52+cable+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": 0.4},
            "cable_2": {"name": "Belden8259", "length_m": 0.6},
        },
        outputs=["top"],
    )
    v_single = solve(single, ["top"], dt, [pulse], SOURCE_ON_50_OHM)[0]
    v_split = solve(split, ["top"], dt, [pulse], SOURCE_ON_50_OHM)[0]
    np.testing.assert_allclose(
        v_split, v_single, rtol=0, atol=5e-4 * np.max(np.abs(v_single))
    )

    # Two outputs with unequal lengths including a zero-length section.
    source = DeviceCircuit(
        ("Ra a 0 50", "Rb b 0 50"),
        {"left": ("a", "0"), "right": ("b", "0")},
        {"left": "a", "right": "b"},
    )
    chain = named_chain(
        {
            "name": "cable+Gali52+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": {"left": 0.0, "right": 0.5}},
            "cable_2": {"name": "Belden8259", "length_m": {"left": 0.2, "right": 0.5}},
        },
        outputs=source.outputs,
    )
    out = solve(chain, ["left", "right"], dt, [pulse, pulse], source)
    t_left = times[int(np.argmax(np.abs(out[0])))]
    t_right = times[int(np.argmax(np.abs(out[1])))]
    assert t_right - t_left == pytest.approx(0.8 / BELDEN.velocity, abs=30e-12)


@pytest.mark.parametrize("small_signal", [False, True])
def test_inline_cable_strip_row_part_of_and_small_signal(tmp_path, small_signal):
    names = ["s0", "s1", "s2", "s3"]
    lines = tuple(f"R{i} {n} 0 50" for i, n in enumerate(names)) + (
        "C01 s0 s1 0.5p",
        "C12 s1 s2 0.5p",
        "C23 s2 s3 0.5p",
    )
    full = DeviceCircuit(
        lines,
        {n: (n, "0") for n in names},
        {n: n for n in names},
    )

    def part_of(hit, margin):
        indices = [names.index(n) for n in hit]
        lo = max(0, min(indices) - margin)
        hi = min(len(names) - 1, max(indices) + margin)
        sub = names[lo : hi + 1]
        sub_set = set(sub)
        sub_lines = tuple(
            line
            for line in lines
            if all(tok in sub_set or tok == "0" for tok in line.split()[1:3])
        )
        return DeviceCircuit(
            sub_lines,
            {n: (n, "0") for n in sub},
            {n: n for n in sub},
        )

    dt, bins = 10e-12, 600
    times = (np.arange(bins) + 0.5) * dt
    curr = np.zeros((4, bins))
    curr[1] = 1e-6 * np.exp(-0.5 * ((times - 0.5e-9) / 60e-12) ** 2)
    currents = tmp_path / "currents.h5"
    append_currents(currents, names, dt, EventCurrents(1, 0.0, curr, np.zeros(4), 0.0))
    chain = named_chain(
        {
            "name": "Gali52+cable+Termination50",
            "cable": {
                "name": "Belden8259",
                "length_m": {"s0": 0.2, "s1": 0.5, "s2": 0.2, "s3": 0.2},
            },
        },
        outputs=names,
    )
    out_part = tmp_path / "part.h5"
    out_full = tmp_path / "full.h5"
    write_waveforms(
        currents,
        out_part,
        chain,
        full,
        None,
        None,
        pulse_edge=["falling"] * 4,
        pre_window_s=0.0,
        post_window_s=0.0,
        part_of=part_of,
        small_signal=small_signal,
    )
    write_waveforms(
        currents,
        out_full,
        chain,
        full,
        None,
        None,
        pulse_edge=["falling"] * 4,
        pre_window_s=0.0,
        post_window_s=0.0,
        small_signal=small_signal,
    )
    ev_part = read_waveforms(out_part).events[0]
    ev_full = read_waveforms(out_full).events[0]
    assert ev_part.electrodes == ev_full.electrodes
    peak = float(np.max(np.abs(ev_full.voltage)))
    np.testing.assert_allclose(
        ev_part.voltage, ev_full.voltage, rtol=0, atol=2e-3 * peak
    )


def test_inline_long_cable_chain_sign_post_window_and_draw_chain(tmp_path):
    bare = named_chain("Gali52+Termination50")
    # 10 m Belden8259 -> ~50.5 ns flight time, exceeding the 20 ns default probe window.
    long_chain = named_chain(
        {
            "name": "Gali52+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": 10.0},
        },
        outputs=["top"],
    )
    assert pulse_edge.chain_sign(long_chain) == pulse_edge.chain_sign(bare)
    bare_post = window.post_window(bare, 1e-12, 10e-12, 200e-9)
    long_post = window.post_window(long_chain, 1e-12, 10e-12, 200e-9)
    # Post window must capture the cable's skin-effect tail after arrival,
    # without including the ~50.5 ns flight time itself.
    assert bare_post < long_post < 25e-9

    response_v = draw_chain.impulse_response(
        "Gali52+cable+Termination50", 1.0, chain=long_chain
    )
    peak_time = float(int(np.argmax(np.abs(response_v))) * draw_chain.IMPULSE_DT_S)
    assert peak_time > 50e-9

    fig_dir = tmp_path / "figs"
    fig_dir.mkdir()
    drawn = draw_chain.schematic(
        "Gali52+cable+Termination50", fig_dir, chain=long_chain
    )
    assert drawn == fig_dir / "schematic.png"
    assert (fig_dir / "schematic.png").stat().st_size > 0
    assert (fig_dir / "schematic.pdf").stat().st_size > 0


@pytest.mark.ngspice
def test_inline_nonlinear_santa_cruz_large_and_small_signal(tmp_path):
    device = DeviceCircuit(
        ("Cdet pad 0 3.608p",), {"top": ("pad", "0")}, {"top": "pad"}
    )
    dt, bins = 10e-12, 1500
    times = (np.arange(bins) + 0.5) * dt
    shape = np.exp(-0.5 * ((times - 0.5e-9) / 100e-12) ** 2)
    shape /= float(np.sum(shape) * dt)  # 1 C normalized pulse

    # Interstage lossy cable (matched Gali52 input): small_signal=False and True agree at 1 fC.
    interstage = named_chain(
        {
            "name": "SantaCruz+cable+Gali52+Termination50",
            "cable": {"name": "Belden8259", "length_m": 0.5},
        },
        outputs=["top"],
    )
    small_curr = tmp_path / "small.h5"
    append_currents(
        small_curr,
        ["top"],
        dt,
        EventCurrents(1, 0.0, (1e-15 * shape)[None, :], np.array([1e-15]), 0.0),
    )
    out_nl = tmp_path / "interstage_nl.h5"
    out_ss = tmp_path / "interstage_ss.h5"
    for target, ss in ((out_nl, False), (out_ss, True)):
        write_waveforms(
            small_curr,
            target,
            interstage,
            device,
            None,
            None,
            pulse_edge=["falling"],
            pre_window_s=0.0,
            post_window_s=0.0,
            small_signal=ss,
        )
    v_nl = read_waveforms(out_nl).events[0].voltage[0]
    v_ss = read_waveforms(out_ss).events[0].voltage[0]
    peak = float(np.max(np.abs(v_nl - v_nl[0])))
    assert peak > 1e-3
    np.testing.assert_allclose(v_ss, v_nl, rtol=0, atol=2e-3 * peak)

    # Pre-preamp lossy cable (mismatched both ends) at large 100 fC signal:
    # small_signal=False must preserve BJT nonlinearity (significantly diverging from linear scaling).
    pre_cable = named_chain(
        {
            "name": "cable+SantaCruz+Gali52+Termination50",
            "cable": {"name": "Belden8259", "length_m": 0.5},
        },
        outputs=["top"],
    )
    large_curr = tmp_path / "large.h5"
    append_currents(
        large_curr,
        ["top"],
        dt,
        EventCurrents(1, 0.0, (100e-15 * shape)[None, :], np.array([100e-15]), 0.0),
    )
    large_nl = tmp_path / "pre_large_nl.h5"
    large_ss = tmp_path / "pre_large_ss.h5"
    for target, ss in ((large_nl, False), (large_ss, True)):
        write_waveforms(
            large_curr,
            target,
            pre_cable,
            device,
            None,
            None,
            pulse_edge=["falling"],
            pre_window_s=0.0,
            post_window_s=0.0,
            small_signal=ss,
        )
    v_large_nl = read_waveforms(large_nl).events[0].voltage[0]
    v_large_ss = read_waveforms(large_ss).events[0].voltage[0]
    nl_peak = float(np.max(np.abs(v_large_nl - v_large_nl[0])))
    ss_peak = float(np.max(np.abs(v_large_ss - v_large_ss[0])))
    assert abs(nl_peak - ss_peak) / nl_peak > 0.01

    # Lossless limit: _solve_lossy_inline on near-zero loss matches direct ngspice T at 100 fC.
    lossless_comp = dataclasses.replace(BELDEN, skin=0.0, dielectric=0.0)
    tiny_loss_comp = dataclasses.replace(BELDEN, skin=1e-18, dielectric=0.0)
    chain_direct = {
        **pre_cable,
        "stages": {
            **pre_cable["stages"],
            "cable": Cable(lossless_comp, {"top": 1.0}),
        },
    }
    chain_bergeron = {
        **pre_cable,
        "stages": {
            **pre_cable["stages"],
            "cable": Cable(tiny_loss_comp, {"top": 1.0}),
        },
    }
    v_direct = solve(chain_direct, ["top"], dt, [100e-15 * shape], device)[0]
    v_bergeron = solve(chain_bergeron, ["top"], dt, [100e-15 * shape], device)[0]
    ref_peak = float(np.max(np.abs(v_direct - v_direct[0])))
    np.testing.assert_allclose(v_bergeron, v_direct, rtol=0, atol=1e-3 * ref_peak)


def test_inline_lossless_cable_adds_no_noise():
    line = dataclasses.replace(BELDEN, skin=0.0, dielectric=0.0)
    quiet = dataclasses.replace(SOURCE_ON_50_OHM, lines=("Rs pad 0 50 noisy=0",))
    load = read_subcircuit_text("load", ".subckt load in\nR in 0 50 noisy=0\n.ends")
    chain = {"stages": {"cable": Cable(line, {"top": 1.0})}, "load": load}
    _, asd = noise_spectra(chain, quiet, 1e6, 1e9)
    np.testing.assert_array_equal(asd, 0)


def test_inline_sections_from_amplifier_settings():
    settings = {
        "name": "cable+Gali52+cable+Termination50",
        "cable": {"name": "Belden8259", "length_m": 0.3},
        "Gali52": {"Rin": 55},
        "cable_2": {"name": "Belden8259", "length_m": 1.0},
    }
    chain = named_chain(settings, outputs=["sensor"])
    stages = chain["stages"]
    assert list(stages) == ["cable", "Gali52", "cable_2"]
    assert stages["cable"].length_m == {"sensor": 0.3}
    assert stages["Gali52"]["elements"]["Rin"]["ohm"] == 55
    assert stages["cable_2"].length_m == {"sensor": 1.0}
    with pytest.raises(ValueError, match="length"):
        named_chain(settings, outputs=["one", "two"])
    with pytest.raises(ValueError, match="cable_2"):
        named_chain({**settings, "cable_2": None}, outputs=["sensor"])
    with pytest.raises(ValueError, match="load"):
        named_chain({"name": "Gali52+cable"}, outputs=["sensor"])


@pytest.mark.ngspice
def test_inline_interstage_cable_with_transistors(record_property):
    settings = {
        "name": "SantaCruz+cable+Gali52+Termination50",
        "cable": {"name": "Belden8259", "length_m": 1.0},
    }
    chain = named_chain(settings, outputs=SOURCE_ON_50_OHM.outputs)
    f, asd = noise_spectra(chain, SOURCE_ON_50_OHM, 1e9, 1.3e9)
    assert f[0] == pytest.approx(1e9)
    assert np.all(np.isfinite(asd) & (asd > 0))
    record_property("interstage_asd_V_per_sqrt_Hz_at_1_GHz", asd[0, 0])
    # Splitting the cable at a matched interface preserves the same spectrum.
    split = named_chain(
        {
            "name": "SantaCruz+cable+cable+Gali52+Termination50",
            "cable": {"name": "Belden8259", "length_m": 0.4},
            "cable_2": {"name": "Belden8259", "length_m": 0.6},
        },
        outputs=SOURCE_ON_50_OHM.outputs,
    )
    _, divided = noise_spectra(split, SOURCE_ON_50_OHM, 1e9, 1.3e9)
    np.testing.assert_allclose(divided, asd, rtol=2e-5, atol=0)
    # A matched source at the cable temperature presents the same thermal
    # source to the transistor preamplifier with or without a cable.
    bare = named_chain("SantaCruz+Gali52+Termination50")
    _, reference = noise_spectra(bare, SOURCE_ON_50_OHM, 1e9, 1.3e9)
    bare["stages"] = {"cable": chain["stages"]["cable"], **bare["stages"]}
    _, front = noise_spectra(bare, SOURCE_ON_50_OHM, 1e9, 1.3e9)
    np.testing.assert_allclose(front, reference, rtol=2e-5, atol=0)


@pytest.mark.ngspice
@pytest.mark.parametrize("length", [1.0, 200.0])
def test_inline_equivalent_preserves_dc_bias(tmp_path, length):
    biased = dataclasses.replace(
        SOURCE_ON_50_OHM, lines=("Vbias vcc 0 1", "Rs vcc pad 50")
    )
    chain = {"stages": {"cable": Cable(BELDEN, {"top": length})}, "load": LOAD}
    deck = spice.write_noise_netlist(
        chain, biased, 1e9, 1e11, {"top": tmp_path / "noise"}
    )
    netlist = tmp_path / "bias.cir"
    netlist.write_text(
        deck.split(".control")[0]
        + ".control\nop\nwrdata dc v(pad) v(out1)\n"
        + "alterparam raser_hz=1e11\nreset\nop\nwrdata dc2 v(pad) v(out1)\n.endc\n.end\n",
        encoding="utf-8",
    )
    subprocess.run(
        [spice._ngspice(), "-b", str(netlist)],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    np.testing.assert_allclose(np.loadtxt(tmp_path / "dc")[[1, 3]], 0.5, rtol=1e-8)
    np.testing.assert_allclose(np.loadtxt(tmp_path / "dc2")[[1, 3]], 0.5, rtol=1e-8)


def test_velocity_of_the_component_is_the_speed_of_light_times_the_factor():
    assert BELDEN.velocity == pytest.approx(299792458.0 * 0.66, rel=1e-12)
    assert ONE_METRE_S == pytest.approx(5.05e-9, abs=0.01e-9)


def test_cable_of_length_zero_leaves_the_waveform_and_its_reference_as_they_are():
    times = np.arange(2000) * 2e-12
    pulse = np.where(times >= 1e-9, np.exp(-(times - 1e-9) / 1e-9), 0.0)

    assert through_cable(BELDEN, 0.0, pulse, 2e-12) == pytest.approx(pulse, abs=1e-12)

    # the level before the pulse is a direct current: a cable passes it whole
    # and moves the pulse the same as without it
    on_a_level = through_cable(BELDEN, 1.0, 0.3 + pulse, 2e-12)
    assert on_a_level == pytest.approx(
        0.3 + through_cable(BELDEN, 1.0, pulse, 2e-12), abs=1e-12
    )
    assert through_cable(BELDEN, 1.0, np.full(2000, 0.3), 2e-12) == pytest.approx(
        0.3, abs=1e-12
    )


def _skin_delay_s(skin, length_m, decay_s, edge_s, at_s):
    """Delay of the 50 % crossing of an edge (error function of width edge_s
    at at_s, then an exponential decay) on a line that has the skin loss alone:
    the pulse folded with the impulse response of the line, whose step response
    is erfc(kappa / (2 sqrt(t))), kappa = length * skin / sqrt(pi)."""
    kappa = length_m * skin / np.sqrt(np.pi)

    def impulse(s):
        return kappa / (2 * np.sqrt(np.pi)) * s**-1.5 * np.exp(-(kappa**2) / (4 * s))

    def pulse(t):
        edge = 0.5 * (1 + erf((t - at_s) / (np.sqrt(2) * edge_s)))
        return edge * np.exp(-np.clip(t - at_s, 0, None) / decay_s)

    def through(t):
        last = t - at_s + 8 * edge_s
        cuts = [0, kappa**2, 10 * kappa**2, 1e-11, 1e-10, last / 4, last / 2, last]
        cuts = sorted({cut for cut in cuts if 0 <= cut <= last})
        return sum(
            quad(lambda s: pulse(t - s) * impulse(s), a, b, limit=400, epsabs=1e-13)[0]
            for a, b in zip(cuts[:-1], cuts[1:])
        )

    window = (at_s - 100e-12, at_s + 300e-12)
    return brentq(lambda t: through(t) - 0.5, *window, xtol=1e-16) - brentq(
        lambda t: pulse(t) - 0.5, *window, xtol=1e-16
    )


def test_a_cable_of_one_metre_moves_the_edge_of_a_pulse_by_its_dispersion():
    # the line with the skin loss of the Belden cable and no dielectric loss,
    # whose dielectric part reaches far before the edge; 3 m is in
    # as well, where the shift is three times larger
    skin_only = dataclasses.replace(BELDEN, dielectric=0.0)
    dt, bins, at, edge, decay = 2e-12, 4000, 1e-9, 50e-12, 1e-9
    times = np.arange(bins) * dt
    pulse = 0.5 * (1 + erf((times - at) / (np.sqrt(2) * edge)))
    pulse = pulse * np.exp(-np.clip(times - at, 0, None) / decay)

    for length in (1.0, 3.0):
        filtered = through_cable(skin_only, length, pulse, dt)
        shift = _crossing(times, filtered, 0.5) - _crossing(times, pulse, 0.5)
        expected = _skin_delay_s(skin_only.skin, length, decay, edge, at)
        # 9 ps for 1 m; what is left is the end of the window, where the
        # record the transform is made on is cut
        assert shift == pytest.approx(expected, abs=0.15e-12 * length)
        assert shift > 8e-12 * length


@pytest.mark.ngspice
def test_lossless_line_matched_on_both_ends_delays_by_its_delay():
    cable = Cable(BELDEN, {"top": 1.0})
    bins = 2400
    times = (np.arange(bins) + 0.5) * DT_S
    step = np.where(times > 1e-9, 1e-6, 0.0)

    bare = solve(CHAIN, ["top"], DT_S, [step], SOURCE_ON_50_OHM)[0]
    delayed = solve(CHAIN, ["top"], DT_S, [step], SOURCE_ON_50_OHM, cable)[0]

    # 1 uA on the 50 Ohm of the source and the line is 25 uV on the load
    assert bare[-1] == pytest.approx(-25e-6, rel=1e-3)
    assert delayed[-1] == pytest.approx(-25e-6, rel=1e-3)
    delay = _crossing(times, -delayed, 12.5e-6) - _crossing(times, -bare, 12.5e-6)
    assert delay == pytest.approx(ONE_METRE_S, abs=DT_S)


def _pulse_events(path, bins):
    """One event: 1 uA from 1 ns on that decays in 1 ns."""
    times = (np.arange(bins) + 0.5) * DT_S
    current = np.where(times > 1e-9, 1e-6 * np.exp(-(times - 1e-9) / 1e-9), 0.0)
    append_currents(
        path, ["top"], DT_S, EventCurrents(7, -1e-9, current[None, :], np.zeros(1), 0.0)
    )


def test_setup_failure_preserves_the_previous_waveforms(tmp_path, monkeypatch):
    currents = tmp_path / "currents.h5"
    out = tmp_path / "readout.h5"
    _pulse_events(currents, 1000)
    old = EventWaveforms(3, 0.0, np.array([[0.0, -1e-3, 0.0]]))
    append_waveforms(out, ["top"], DT_S, 0.0, old, pulse_edge=["falling"])
    previous = out.read_bytes()

    def run(seed, cable):
        write_waveforms(
            currents,
            out,
            CHAIN,
            SOURCE_ON_50_OHM,
            seed,
            cable,
            pulse_edge=["falling"],
            pre_window_s=0.0,
            post_window_s=0.0,
        )

    with pytest.raises(ValueError, match="no length.*top"):
        run(None, Cable(BELDEN, {}))
    assert out.read_bytes() == previous

    def failed_spectrum(*args):
        raise RuntimeError("noise analysis failed")

    monkeypatch.setattr(job, "noise_spectra", failed_spectrum)
    with pytest.raises(RuntimeError, match="noise analysis failed"):
        run(17, None)
    assert out.read_bytes() == previous


@pytest.mark.parametrize("window", ["pre_window_s", "post_window_s"])
@pytest.mark.parametrize("duration", [-2 * DT_S, -0.1 * DT_S, np.nan, np.inf, -np.inf])
def test_invalid_window_on_a_miss_preserves_previous_waveforms(
    tmp_path, window, duration
):
    currents = tmp_path / "currents.h5"
    out = tmp_path / "readout.h5"
    event = EventCurrents(7, -1e-9, np.zeros((1, 10)), np.zeros(1), 0.0)
    append_currents(currents, ["top"], DT_S, event)
    old = EventWaveforms(3, 0.0, np.array([[0.0, -1e-3, 0.0]]))
    append_waveforms(out, ["top"], DT_S, 0.0, old, pulse_edge=["falling"])
    previous = out.read_bytes()
    windows = {"pre_window_s": 0.0, "post_window_s": 0.0}
    windows[window] = duration

    with pytest.raises(ValueError, match=window):
        write_waveforms(
            currents,
            out,
            CHAIN,
            SOURCE_ON_50_OHM,
            None,
            None,
            pulse_edge=["falling"],
            **windows,
        )
    assert out.read_bytes() == previous


def test_miss_keeps_the_cable_window_without_allocating_padded_currents(
    tmp_path, monkeypatch
):
    currents = tmp_path / "currents.h5"
    out = tmp_path / "readout.h5"
    event = EventCurrents(7, -1e-9, np.zeros((1, 10)), np.zeros(1), 0.0)
    append_currents(currents, ["top"], DT_S, event)
    monkeypatch.setattr(np, "pad", lambda *args: pytest.fail("padded a miss"))
    write_waveforms(
        currents,
        out,
        CHAIN,
        SOURCE_ON_50_OHM,
        None,
        Cable(BELDEN, {"top": 1.0}),
        pulse_edge=["falling"],
        pre_window_s=3 * DT_S,
        post_window_s=5 * DT_S,
    )
    (record,) = read_waveforms(out).events
    assert record.event == 7 and record.electrodes == []
    assert record.t0 == event.t0 - 3 * DT_S
    assert record.voltage.shape == (0, 1600)  # 90 ps + 5.05 ns rounds up to 8 ns


@pytest.mark.ngspice
def test_cable_window_covers_the_delay_and_the_pulse_comes_later_by_it(tmp_path):
    bins = 1000
    currents = tmp_path / "currents.h5"
    _pulse_events(currents, bins)
    cable = Cable(BELDEN, {"top": 1.0})
    for name, given in (("bare", None), ("cable", cable)):
        write_waveforms(
            currents,
            tmp_path / f"{name}.h5",
            CHAIN,
            SOURCE_ON_50_OHM,
            None,
            given,
            pulse_edge=["falling"],
            pre_window_s=0.0,
            post_window_s=0.0,
        )
    bare = read_waveforms(tmp_path / "bare.h5").events[0]
    delayed = read_waveforms(tmp_path / "cable.h5").events[0]

    assert bare.voltage.shape == (1, bins)
    assert delayed.voltage.shape == (1, 4000)  # 5 ns + 5.05 ns rounds up to 20 ns
    assert delayed.t0 == bare.t0
    level = 0.5 * np.abs(bare.voltage).max()
    times = np.arange(4000) * DT_S
    shift = _crossing(times, -delayed.voltage[0], level) - _crossing(
        times[:bins], -bare.voltage[0], level
    )
    # the delay and, on top of it, the dispersion of a metre: a few ps
    assert shift - ONE_METRE_S == pytest.approx(0.0, abs=20e-12)
    assert shift > ONE_METRE_S


@pytest.mark.ngspice
def test_noise_of_a_cable_is_that_of_the_circuit_times_its_loss(tmp_path):
    bins = 1000
    currents = tmp_path / "currents.h5"
    _pulse_events(currents, bins)
    cable = Cable(BELDEN, {"top": 30.0})
    for name, seed in (("quiet", None), ("noisy", 5)):
        write_waveforms(
            currents,
            tmp_path / f"{name}.h5",
            CHAIN,
            SOURCE_ON_50_OHM,
            seed,
            cable,
            pulse_edge=["falling"],
            pre_window_s=0.0,
            post_window_s=0.0,
        )
    quiet = read_waveforms(tmp_path / "quiet.h5").events[0].voltage[0]
    noisy = read_waveforms(tmp_path / "noisy.h5").events[0].voltage[0]

    count = len(quiet)
    assert count == 40000  # 5 ns + 151.6 ns rounds up to 200 ns
    frequencies, densities = noise_spectra(
        CHAIN, SOURCE_ON_50_OHM, LOWEST_NOISE_HZ, 0.5 / DT_S
    )
    expected = noise_from_spectrum(
        frequencies,
        densities[0] * np.abs(cable.transfer("top", frequencies)),
        count,
        DT_S,
        np.random.default_rng([5, 7, 0]),
    )
    assert noisy - quiet == pytest.approx(expected, abs=1e-12)
    # the cable takes much of the noise: more than the 50 Ohm alone has
    without = noise_from_spectrum(
        frequencies, densities[0], count, DT_S, np.random.default_rng([5, 7, 0])
    )
    assert np.std(expected) < 0.9 * np.std(without)


def _kwargs(length_m):
    return {"cable": {"name": "Belden8259", "length_m": length_m}}


def test_no_cable_setting_is_a_read_out_without_cable():
    assert cable_of({}, "det", ["top"]) is None
    assert cable_of({"cable": None}, "det", ["top"]) is None


def test_lengths_of_the_cable_are_one_for_each_output():
    cable = cable_of(_kwargs({"a": 1, "b": 0.0}), "det", ["a", "b"])
    assert cable.length_m == {"a": 1.0, "b": 0.0}
    assert cable.delay_s("a") == pytest.approx(ONE_METRE_S, rel=1e-12)
    assert cable.delay_s("b") == 0.0


def test_a_length_missing_for_an_output_is_named():
    with pytest.raises(
        ValueError,
        match=r"^readout\.cable\.length_m\.b is missing: give a cable length in m for each output of det \(.*'a', 'b'.*\)$",
    ):
        cable_of(_kwargs({"a": 1.0}), "det", ["a", "b"])
    # a name of a cable alone has no length for any output
    with pytest.raises(ValueError, match=r"length_m\.a is missing"):
        cable_of({"cable": "Belden8259"}, "det", ["a", "b"])


def test_a_length_for_a_channel_the_circuit_has_not_is_refused():
    with pytest.raises(
        ValueError,
        match=r"^readout\.cable\.length_m has unknown channels \['c'\]; the outputs of det are .*'a'.*$",
    ):
        cable_of(_kwargs({"a": 1.0, "c": 1.0}), "det", ["a"])


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf"), "long", True])
def test_a_length_that_is_not_a_finite_non_negative_number_is_refused(value):
    with pytest.raises(
        ValueError,
        match=r"^readout\.cable\.length_m\.a must be a finite non-negative number in m, not ",
    ):
        cable_of(_kwargs({"a": value}), "det", ["a"])


def test_cable_of_uses_recorded_snapshot_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cable_mod,
        "read_cable",
        lambda name: (_ for _ in ()).throw(
            AssertionError("should not read disk when _files['cable'] is present")
        ),
    )
    cable = cable_of(
        {
            "cable": {"name": "BeldenX", "length_m": {"top": 1.5}},
            "_files": {
                "cable": {
                    "name": "BeldenX",
                    "sha256": "0" * 64,
                    "impedance_ohm": 50,
                    "velocity_factor": 0.5,
                    "attenuation_db_per_m": {"100": 0.177, "1000": 0.748},
                    "source": "test data sheet",
                }
            },
        },
        "dev",
        ["top"],
    )

    assert cable.component.impedance_ohm == 50.0
    assert cable.delay_s("top") == pytest.approx(1.5 / (SPEED_OF_LIGHT * 0.5))


# Deliberate change: taking voltage[:, :1] as DC rest in _small_signals
# instead of exact dc_outputs() contaminates short lossy cable baselines
# with the probe FFT fractional-delay precursor (~185% error).
def test_inline_short_lossy_cable_small_signal_matches_direct_solve(tmp_path):
    dt = 5e-12
    chain = {"stages": {"cable": Cable(BELDEN, {"top": 0.01})}, "load": LOAD}
    cur = 1e-6 * np.exp(-0.5 * ((np.arange(1000) - 300.0) / 50.0) ** 2)
    cpath = tmp_path / "cur.h5"
    append_currents(
        cpath,
        ["top"],
        dt,
        EventCurrents(1, 0.0, cur.reshape(1, -1), np.array([1.0]), 1.0),
    )
    out_nl = tmp_path / "nl.h5"
    out_ss = tmp_path / "ss.h5"
    for out, ss in ((out_nl, False), (out_ss, True)):
        write_waveforms(
            cpath,
            out,
            chain,
            SOURCE_ON_50_OHM,
            None,
            None,
            pulse_edge=["rising"],
            pre_window_s=500 * dt,
            post_window_s=1000 * dt,
            small_signal=ss,
        )
    v_nl = read_waveforms(out_nl).events[0].voltage[0]
    v_ss = read_waveforms(out_ss).events[0].voltage[0]
    peak = float(np.max(np.abs(v_nl)))
    assert peak > 20e-6
    assert float(np.max(np.abs(v_ss[:200]))) < 1e-12
    assert float(np.max(np.abs(v_ss[:500] - v_nl[:500]))) / peak < 1e-3
    assert float(np.max(np.abs(v_ss - v_nl))) / peak < 1e-3


# Deliberate change: normalizing upstream cable cut residual by amplified
# output voltage or stopping on iteration 1 drops mismatched reflections
# behind high-gain unilateral amplifiers.
def test_inline_cable_before_high_gain_stages_converges_independently_of_output_gain():
    import copy

    from raser.core.field.device_circuit import planar_circuit
    from raser.core.readout.circuit import read_subcircuit
    from raser.supports.components import component_path

    dt = 5e-12
    bins = 4000
    t = np.arange(bins) * dt
    cur = (1e-9 * np.exp(-0.5 * ((t - 1e-9) / 150e-12) ** 2)).reshape(1, -1)
    bbc = read_subcircuit(component_path("afe", "BroadBandCividec.cir"))
    load = read_subcircuit(component_path("afe", "Termination50.cir"))
    dev = planar_circuit("top", 1e-12)

    scaled = {}
    for gain in (200.0, 2.0, 0.02):
        s1 = copy.deepcopy(bbc)
        s1["elements"]["Rq"]["ohm"] = 180.0
        s2 = copy.deepcopy(bbc)
        s3 = copy.deepcopy(bbc)
        s3["elements"]["E1"]["gain"] = gain
        chain = {
            "stages": {
                "cable": Cable(BELDEN, {"top": 0.5}),
                "BroadBandCividec": s1,
                "BroadBandCividec_2": s2,
                "BroadBandCividec_3": s3,
            },
            "load": load,
        }
        scaled[gain] = solve(chain, ["top"], dt, cur, dev)[0] * (200.0 / gain)

    peak = float(np.max(np.abs(scaled[2.0])))
    echo_mask = (t >= 8e-9) & (t <= 12.5e-9)
    assert float(np.max(np.abs(scaled[200.0][echo_mask]))) > 0.3 * peak
    assert float(np.max(np.abs(scaled[200.0] - scaled[2.0]))) / peak < 1e-5
    assert float(np.max(np.abs(scaled[200.0] - scaled[0.02]))) / peak < 1e-5


# Deliberate change: declaring post_window settled before a full round-trip
# (2 * delay_s) misses late mismatched echoes on long cables.
def test_post_window_captures_round_trip_echo_on_mismatched_long_cable():
    load_100 = {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 100.0}},
    }
    chain = {"stages": {"cable": Cable(BELDEN, {"probe": 5.0})}, "load": load_100}
    pw = window.post_window(chain, 1e-12, 5e-12, 200e-9)
    # 5 m Belden8259 one-way delay is ~25.27 ns; first round-trip echo arrives
    # ~50.5 ns after the direct pulse and peaks >10% of the main pulse.
    assert pw > 55e-9
    assert pw < 200e-9


# Deliberate change: keeping network impulse_response fixed at 2000 bins (20 ns)
# misses pulses delayed by long inline cables.
def test_network_impulse_response_extends_bins_for_long_inline_cable():
    from types import SimpleNamespace

    from raser.core.readout import network

    dev = SimpleNamespace(x_ele_num=1, y_ele_num=1, l_x=100.0, l_y=100.0, p_x=100.0, p_y=100.0)
    circuit = DeviceCircuit(
        lines=("Clayer_n0 top_pad 0 1e-12",),
        sources={"n0": ("top_pad", "0")},
        outputs={"top": "top_pad"},
    )
    chain = {"stages": {"cable": Cable(BELDEN, {"top": 10.0})}, "load": LOAD}
    bins = network.network_bins(chain, ["top"])
    assert bins > network.NETWORK_BINS + 5000
    v = network.impulse_response(dev, circuit, chain, np.array([[50.0, 50.0]]))
    assert v.shape == (1, 1, bins)
    peak_idx = int(np.argmax(np.abs(v[0, 0])))
    assert float(np.abs(v[0, 0, peak_idx])) > 1e-4
    assert peak_idx * network.NETWORK_DT_S > 50e-9


# Deliberate change: per-cut residual scaling without stage grouping or an
# unexcited-block DC shortcut stalls convergence at 64 iterations when one
# channel of a two-channel nonlinear SantaCruz circuit has zero excitation.
@pytest.mark.ngspice
def test_inline_lossy_two_channel_single_excited_with_santacruz_converges():
    import warnings

    from raser.core.current.currents import Currents, EventCurrents
    from raser.core.field.device_circuit import planar_circuit
    from raser.core.readout.job import _small_signals

    c_f = 3.608e-12
    two_ch = DeviceCircuit(
        lines=(f"C1 top1 0 {c_f:.17g}", f"C2 top2 0 {c_f:.17g}"),
        sources={"top1": ("0", "top1"), "top2": ("0", "top2")},
        outputs={"top1": "top1", "top2": "top2"},
        alike=(("top1", "top2"),),
    )
    coupled_ch = DeviceCircuit(
        lines=(
            f"C1 top1 0 {c_f:.17g}",
            f"C2 top2 0 {c_f:.17g}",
            "Cm top1 top2 1e-14",
        ),
        sources={"top1": ("0", "top1"), "top2": ("0", "top2")},
        outputs={"top1": "top1", "top2": "top2"},
        alike=(("top1", "top2"),),
    )
    one_ch = planar_circuit("top1", c_f)
    dt = 5e-12
    bins = 2000
    currents_2 = np.zeros((2, bins), dtype=np.float64)
    currents_2[0, 256] = 1e-15 / dt
    currents_2_swapped = np.zeros((2, bins), dtype=np.float64)
    currents_2_swapped[1, 256] = 1e-15 / dt
    currents_1 = currents_2[:1]

    chain_2 = named_chain(
        {
            "name": "cable+SantaCruz+Gali52+Termination50",
            "cable": {"name": "Belden8259", "length_m": {"top1": 0.1, "top2": 0.1}},
        },
        outputs=["top1", "top2"],
    )
    chain_1 = named_chain(
        {
            "name": "cable+SantaCruz+Gali52+Termination50",
            "cable": {"name": "Belden8259", "length_m": 0.1},
        },
        outputs=["top1"],
    )
    chain_mixed = named_chain(
        {
            "name": "cable+SantaCruz+Gali52+Termination50",
            "cable": {"name": "Belden8259", "length_m": {"top1": 0.0, "top2": 0.1}},
        },
        outputs=["top1", "top2"],
    )

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)

        out_2 = solve(
            chain_2, ["top1", "top2"], dt, currents_2, two_ch, compress_zeros=True
        )
        out_1 = solve(chain_1, ["top1"], dt, currents_1, one_ch, compress_zeros=True)
        dc_2 = spice.dc_outputs(chain_2, ["top1", "top2"], two_ch)
        peak = float(np.max(np.abs(out_1[0] - dc_2[0])))
        assert peak > 1e-3
        assert float(np.max(np.abs(out_2[0] - out_1[0]))) / peak < 1e-4
        assert float(np.max(np.abs(out_2[1] - dc_2[1]))) < 1e-12

        ev_cur = np.zeros((2, 500), dtype=np.float64)
        ev_cur[0, 10] = 1e-15 / dt
        cur_obj = Currents(
            electrodes=["top1", "top2"],
            dt=dt,
            events=[
                EventCurrents(
                    event=1,
                    t0=0.0,
                    current=ev_cur,
                    charge=np.array([1e-15, 0.0], dtype=np.float64),
                    pairs=6241.5,
                )
            ],
        )
        batches = list(
            _small_signals(chain_2, cur_obj, two_ch, None, None, 256, 500, bins)
        )
        assert len(batches) == 1 and len(batches[0]) == 1
        _, solved_ss = batches[0][0]
        assert set(solved_ss) == {"top1", "top2"}
        assert float(np.max(np.abs(solved_ss["top1"] - dc_2[0]))) > 1e-3
        assert float(np.max(np.abs(solved_ss["top2"] - dc_2[1]))) < 1e-12

        # Mixed 0 m (excited) and 0.1 m (unexcited) cuts must also converge cleanly.
        out_mixed = solve(
            chain_mixed, ["top1", "top2"], dt, currents_2, two_ch, compress_zeros=True
        )
        dc_mixed = spice.dc_outputs(chain_mixed, ["top1", "top2"], two_ch)
        assert float(np.max(np.abs(out_mixed[0] - dc_mixed[0]))) > 1e-3
        assert float(np.max(np.abs(out_mixed[1] - dc_mixed[1]))) < 1e-9

        # Weakly coupled (10 fF) equal-length and mixed-length channels must
        # converge cleanly without RuntimeWarning and preserve swap symmetry.
        out_c1 = solve(
            chain_2, ["top1", "top2"], dt, currents_2, coupled_ch, compress_zeros=True
        )
        out_c2 = solve(
            chain_2,
            ["top1", "top2"],
            dt,
            currents_2_swapped,
            coupled_ch,
            compress_zeros=True,
        )
        dc_c = spice.dc_outputs(chain_2, ["top1", "top2"], coupled_ch)
        xtalk = float(np.max(np.abs(out_c1[1] - dc_c[1])))
        assert xtalk > 1e-5
        assert float(np.max(np.abs(out_c1[0] - out_c2[1]))) < 1e-12
        assert float(np.max(np.abs(out_c1[1] - out_c2[0]))) < 1e-12

        out_cm = solve(
            chain_mixed,
            ["top1", "top2"],
            dt,
            currents_2,
            coupled_ch,
            compress_zeros=True,
        )
        dc_cm = spice.dc_outputs(chain_mixed, ["top1", "top2"], coupled_ch)
        assert float(np.max(np.abs(out_cm[1] - dc_cm[1]))) > 1e-5


def test_chain_at_preserves_inline_cable_and_adjusts_amplifier_temperature():
    from raser.core.field.device_circuit import planar_circuit
    from raser.core.readout.circuit import chain_at, read_afe
    from raser.core.readout.job import noise_spectra

    chain = named_chain(
        {
            "name": "ABCStar+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": 10.0},
        },
        outputs=["top"],
    )
    cold = chain_at(chain, 243.15)
    cold_dev = chain_at(chain, 243.15, from_device=True)
    assert cold == cold_dev
    assert isinstance(cold["stages"]["cable"], Cable)
    assert cold["stages"]["cable"] == chain["stages"]["cable"]
    assert cold["load"]["elements"]["R1"]["dtemp"] == pytest.approx(243.15 - 300.15)

    # Serialized afe snapshot from read_afe also passes through chain_at.
    afe_snap = read_afe("ABCStar+cable+Termination50")
    afe_cold = chain_at(afe_snap, 243.15)
    assert afe_cold["stages"]["cable"] == afe_snap["stages"]["cable"]
    assert afe_cold["load"]["elements"]["R1"]["dtemp"] == pytest.approx(243.15 - 300.15)

    # Cold front end + room-temperature (300.15 K) inline lossy cable: total noise
    # is below warm everywhere, and above pure sqrt(243.15/300.15) scaling where
    # cable loss emits 300.15 K thermal noise.
    circuit = planar_circuit("top", 3.5e-12)
    _, warm_psd = noise_spectra(chain, circuit, 1e3, 1e9)
    _, cold_psd = noise_spectra(cold, circuit, 1e3, 1e9)
    ratio = cold_psd[0] / warm_psd[0]
    scale = math.sqrt(243.15 / 300.15)
    assert np.all(ratio < 1.0)
    assert float(ratio[-1]) > scale + 1e-3

    # Device-model stage with inline cable still refuses explicit override.
    bjt_chain = named_chain(
        {
            "name": "SantaCruz+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": 1.0},
        },
        outputs=["top"],
    )
    assert chain_at(bjt_chain, 243.15, from_device=True) == bjt_chain
    with pytest.raises(ValueError, match="the stage SantaCruz has device models"):
        chain_at(bjt_chain, 243.15)


def test_enc_with_inline_lossy_cable_and_unequal_alike_strips(tmp_path):
    import dataclasses

    from raser.core.field.device_circuit import planar_circuit, row_of_electrodes
    from raser.core.readout.waveforms import read_enc

    dt = 50e-12
    # Single-channel ABCStar+cable+Termination50 with pre_window_s=0.0
    cur_1 = np.zeros((1, 4), dtype=np.float64)
    cur_1[0, 0] = 1e-15 / dt
    src_1, dst_1 = tmp_path / "cur1.h5", tmp_path / "wf1.h5"
    append_currents(
        src_1,
        ["top"],
        dt,
        EventCurrents(0, 0.0, cur_1, np.array([1e-15]), 0.0),
    )
    chain_1 = named_chain(
        {
            "name": "ABCStar+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": 1.0},
        },
        outputs=["top"],
    )
    write_waveforms(
        src_1,
        dst_1,
        chain_1,
        planar_circuit("top", 3.5e-12),
        7,
        None,
        pre_window_s=0.0,
        post_window_s=240e-9,
    )
    enc_1, idx_1, inj_1 = read_enc(dst_1)
    assert idx_1.tolist() == [0]
    assert np.isfinite(inj_1).all()
    assert enc_1[0] == pytest.approx(inj_1[0], rel=5e-3)

    # Coupled alike strips with unequal inline cables must each get their own ENC
    row = row_of_electrodes([planar_circuit(name, 5e-12) for name in "ab"], [1e-12])
    grouped = dataclasses.replace(row, alike=(("a", "b"),))
    src_2, dst_2 = tmp_path / "cur2.h5", tmp_path / "wf2.h5"
    for ev_i in range(2):
        arr = np.zeros((2, 4), dtype=np.float64)
        arr[ev_i, 0] = 1e-15 / dt
        append_currents(
            src_2,
            ["a", "b"],
            dt,
            EventCurrents(ev_i, 0.0, arr, arr.sum(axis=1) * dt, 0.0),
        )
    chain_2 = named_chain(
        {
            "name": "BroadBandCividec+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": {"a": 30.0, "b": 0.1}},
        },
        outputs=["a", "b"],
    )
    write_waveforms(
        src_2,
        dst_2,
        chain_2,
        grouped,
        7,
        None,
        pre_window_s=0.0,
        post_window_s=100e-9,
    )
    enc_2, idx_2, inj_2 = read_enc(dst_2)
    assert idx_2.tolist() == [0, 1]
    assert np.isfinite(inj_2).all()
    assert inj_2[0] != pytest.approx(inj_2[1], rel=0.05)
    assert enc_2 == pytest.approx(inj_2, rel=5e-3)
