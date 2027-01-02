"""Event currents convolved with cached source responses."""

from threading import current_thread
from unittest.mock import patch

import h5py
import numpy as np
import pytest

from raser.core.current.currents import CurrentsWriter, EventCurrents
from raser.core.field.device_circuit import DeviceCircuit, planar_circuit
from raser.core.readout import job
from raser.core.readout.cable import Cable, read_cable
from raser.core.readout.circuit import named_chain
from raser.core.readout.waveforms import read_waveforms

DT = 5e-12


def _currents(path, names, *traces):
    with CurrentsWriter(path, names, DT) as writer:
        writer.create()
        for k, trace in enumerate(traces):
            writer.append(
                EventCurrents(k + 3, k * DT, trace, trace.sum(axis=1) * DT, 0.0)
            )


def _read(
    tmp_path, circuit, *, chain="Termination50", seed=None, cable=None, **options
):
    path = tmp_path / "readout.h5"
    job.write_waveforms(
        tmp_path / "current.h5",
        path,
        named_chain(chain),
        circuit,
        seed,
        cable,
        pulse_edge=["rising"] * len(circuit.outputs),
        pre_window_s=8 * DT,
        post_window_s=24 * DT,
        **options,
    )
    return read_waveforms(path).events


def test_empty_file_and_zero_current_need_no_probe(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("No source was active")

    monkeypatch.setattr(job, "solve", unexpected)
    circuit = planar_circuit("top", 10e-12)
    path = tmp_path / "current.h5"
    _currents(path, ["top"])
    assert _read(tmp_path, circuit, small_signal=True) == []
    _currents(path, ["top"], np.zeros((1, 23)))
    (event,) = _read(tmp_path, circuit, small_signal=True)
    assert event.voltage.shape == (0, 80)  # 275 ps rounds up to 400 ps
    assert event.t0 == -8 * DT


def test_active_electrode_without_a_source_is_rejected(tmp_path):
    currents = np.array([[0.0], [1e-6]])
    _currents(tmp_path / "current.h5", ["top", "guard"], currents)
    with pytest.raises(ValueError, match="No readout current source.*guard"):
        _read(tmp_path, planar_circuit("top", 10e-12), small_signal=True)


def test_unsegmented_transients_use_only_connected_electrodes(tmp_path):
    top, guard = np.eye(2)[:, :, None] * 1e-6
    _currents(tmp_path / "current.h5", ["top", "guard"], guard, top, top + guard)
    empty, connected, both = _read(tmp_path, planar_circuit("top", 10e-12))
    assert empty.electrodes == []
    assert connected.electrodes == both.electrodes == ["top"]
    assert connected.voltage.max() > 0
    np.testing.assert_array_equal(connected.voltage, both.voltage)


def test_unsegmented_convolution_accepts_an_inactive_extra_electrode(tmp_path):
    _currents(tmp_path / "current.h5", ["top", "guard"], np.array([[1e-6], [0.0]]))
    (event,) = _read(tmp_path, planar_circuit("top", 10e-12), small_signal=True)
    assert event.electrodes == ["top"]
    assert event.voltage.max() > 0


def test_only_local_circuits_evict_the_least_recently_used_source(
    tmp_path, monkeypatch
):
    # Each pair of strips shares a local circuit. The independent 50 ohm
    # loads give an exact response without starting ngspice for every strip.
    def circuit(names):
        return DeviceCircuit(
            lines=(),
            sources={name: ("0", name) for name in names},
            outputs={name: name for name in names},
        )

    names = [f"strip{i}" for i in range(66)]
    pairs = [circuit(names[i : i + 2]) for i in range(0, len(names), 2)]

    def part_of(hit, margin):
        return pairs[names.index(hit[0]) // 2]

    probes = []

    def solve(chain, electrodes, dt, currents, *args, **kwargs):
        probes.append(electrodes[np.nonzero(currents)[0].item()])
        return 50 * currents

    monkeypatch.setattr(job, "solve", solve)
    # Fill 64 entries, refresh strip0 and add strip64 in the next batch.
    # Only strip1 should need a new probe in the final batch.
    order = [*range(64), 0, *([64] * 31), 0, 1]
    pulses = np.eye(len(names))[:, :, None] * 1e-6
    _currents(tmp_path / "current.h5", names, *pulses[order])
    for local in (part_of, None):
        probes.clear()
        events = _read(tmp_path, circuit(names), small_signal=True, part_of=local)
        assert probes == names[:65] + (["strip1"] if local else [])
        for event, index in zip(events, order, strict=True):
            assert event.electrodes == [names[index]]
            assert event.voltage[0, 8] == pytest.approx(50e-6)


def test_parallel_noise_keeps_event_order_and_one_probe_across_batches(
    tmp_path, monkeypatch
):
    circuit = planar_circuit("top", 10e-12)
    traces = [np.full((1, k + 1), (-1) ** k * 1e-6) for k in range(34)]
    # The last event raises the common duration from 400 ps to 500 ps.
    traces.append(np.full((1, 55), 1e-6))
    _currents(tmp_path / "current.h5", ["top"], *traces)
    monkeypatch.setattr(job.process, "available_cpus", lambda: 4)
    monkeypatch.setenv(job.process.LOCAL_WORKERS_ENV, "4")
    serial = _read(tmp_path, circuit, small_signal=True, seed=37)
    monkeypatch.setenv(job.process.LOCAL_WORKERS_ENV, "1")
    main = current_thread()
    solve = job.solve

    def probe(*args, **kwargs):
        assert current_thread() is main
        return solve(*args, **kwargs)

    with (
        patch.object(job, "solve", side_effect=probe) as calls,
        patch.object(job, "band_power", wraps=job.band_power) as integrate,
    ):
        parallel = _read(tmp_path, circuit, small_signal=True, seed=37)
    calls.assert_called_once()
    integrate.assert_called_once()
    np.testing.assert_array_equal(
        integrate.call_args.args[2], job.fft_bin_edges(100, DT)
    )
    assert [event.event for event in parallel] == list(range(3, 38))
    for k, (a, b) in enumerate(zip(serial, parallel, strict=True)):
        assert a.voltage.shape == (1, 100)
        assert a.t0 == b.t0 == k * DT - 8 * DT
        np.testing.assert_array_equal(a.voltage, b.voltage)


@pytest.mark.parametrize(
    "chain",
    [
        "Termination50",
        "BroadBandCividec+Termination50",
        "ChargeSensitiveCremat+Termination50",
        "Gali52+Termination50",
    ],
)
def test_lti_chain_matches_transients_and_rc_step(tmp_path, chain, monkeypatch):
    monkeypatch.setenv("PATH", "")
    circuit = planar_circuit("top", 10e-12)
    step = np.full((1, 450), 1e-6)
    late = np.zeros((1, 517))
    late[0, -20:] = -2e-6
    _currents(tmp_path / "current.h5", ["top"], step, late, -step)
    direct = _read(tmp_path, circuit, chain=chain, small_signal=False)
    probes = []
    solve = job.solve

    def counted(*args, **kwargs):
        assert kwargs["compress_zeros"] is True
        probes.append(args[3].copy())
        voltage = solve(*args, **kwargs)
        # A probe starting in bin 1 leaves the preceding rest voltage exact.
        np.testing.assert_array_equal(voltage[:, 0], 0)
        return voltage

    monkeypatch.setattr(job, "solve", counted)
    result = _read(tmp_path, circuit, chain=chain, small_signal=True)
    (probe,) = probes
    # 549 bins at 5 ps round up to 4 ns. The probe has one extra rest bin.
    assert probe.shape == (1, 800 - 8 + 1)
    assert np.count_nonzero(probe) == 1
    assert probe.sum() * DT == pytest.approx(1e-15, abs=1e-28)
    for event, reference in zip(result, direct, strict=True):
        assert event.voltage.shape == reference.voltage.shape == (1, 800)
        assert (event.event, event.t0) == (reference.event, reference.t0)
        peak = np.abs(reference.voltage).max()
        assert peak > 0
        assert np.max(np.abs(event.voltage - reference.voltage)) < 1e-4 * peak
    np.testing.assert_array_equal(result[0].voltage, -result[2].voltage)
    assert np.max(np.abs(result[1].voltage[:, :505])) < 1e-15
    if chain == "Termination50":
        # RC driven by a PWL step rising over one bin. Its first stored
        # nonzero sample is at the end of the ramp.
        x = DT / (50 * 10e-12)
        expected = 50e-6 * (1 + np.expm1(-x) / x * np.exp(-x * np.arange(450)))
        np.testing.assert_allclose(
            result[0].voltage[0, 8:458], expected, atol=1e-9, rtol=0
        )


def test_two_sources_superpose_on_one_dc_level_in_file_order(tmp_path, monkeypatch):
    circuit = DeviceCircuit(
        lines=("Vbias bias 0 0.2", "Rbias bias pad 50"),
        sources={"left": ("0", "pad"), "right": ("pad", "0")},
        outputs={"sum": "pad"},
    )
    right = np.zeros((2, 60))
    right[0, 10:30] = 4e-6
    left = np.zeros_like(right)
    left[1, 20:40] = 7e-6
    _currents(tmp_path / "current.h5", ["right", "left"], right, left, right + left)
    solve = job.solve
    probes = []

    def counted(*args, **kwargs):
        probes.append(np.nonzero(args[3])[0].item())
        return solve(*args, **kwargs)

    monkeypatch.setattr(job, "solve", counted)
    a, b, both = _read(tmp_path, circuit, small_signal=True)
    assert sorted(probes) == [0, 1]
    expected = 0.1 + 25 * np.pad(left[1:] - right[:1], ((0, 0), (8, 32)))
    np.testing.assert_allclose(both.voltage, expected, rtol=0, atol=1e-14)
    np.testing.assert_allclose(
        both.voltage, a.voltage + b.voltage - 0.1, rtol=0, atol=1e-15
    )


def test_cable_delay_losses_and_seeded_noise_are_shared(tmp_path, monkeypatch):
    circuit = planar_circuit("top", 10e-12)
    cable = Cable(read_cable("Belden8259"), {"top": 0.1})
    pulse = np.zeros((1, 300))
    pulse[0, 0:80] = 1e-6
    _currents(tmp_path / "current.h5", ["top"], pulse)
    noise = []
    draw = job.noise_from_bin_power

    def capture(*args):
        noise.append(draw(*args))
        return noise[-1]

    monkeypatch.setattr(job, "noise_from_bin_power", capture)
    path = tmp_path / "readout.h5"
    for mode in (False, True):
        _read(tmp_path, circuit, cable=cable, seed=932, small_signal=mode)
        path.rename(tmp_path / f"{mode}.h5")
    np.testing.assert_array_equal(noise[0], noise[1])
    assert noise[0].std() > 0
    with h5py.File(tmp_path / "False.h5") as a, h5py.File(tmp_path / "True.h5") as b:
        assert set(a.attrs) == set(b.attrs)
        for key in a.attrs:
            np.testing.assert_array_equal(a.attrs[key], b.attrs[key])
        assert set(a) == set(b)
        for key in a:
            assert (a[key].shape, a[key].dtype, a[key].compression) == (
                b[key].shape,
                b[key].dtype,
                b[key].compression,
            )
            if key != "voltage":
                np.testing.assert_array_equal(a[key][:], b[key][:])
        delay = int(np.ceil(cable.delay_s("top") / DT))
        assert 400 < 332 + delay < 500
        assert b["count"][0] == len(noise[1]) == 500  # 2.5 ns including cable
        trace = b["voltage"][:] - noise[1]
        assert np.argmax(trace) >= 8 + delay
        assert np.max(np.abs(a["voltage"][:] - b["voltage"][:])) < 1e-3 * trace.max()
