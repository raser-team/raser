from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread
from unittest.mock import patch

import h5py
import numpy as np
import pytest

from raser.core.current.currents import CurrentsWriter, EventCurrents
from raser.core.field.device_circuit import planar_circuit
from raser.core.readout import job
from raser.core.readout.circuit import named_chain
from raser.core.readout.waveforms import read_waveforms
from raser.supports import process


def _write(tmp_path, name, events, seed=None):
    source = tmp_path / f"{name}.current.h5"
    target = tmp_path / f"{name}.readout.h5"
    dt = 5e-12
    with CurrentsWriter(source, ["top"], dt) as writer:
        for number, amps in events:
            pulse = np.array([[0.0, amps, 0.0]])
            writer.append(EventCurrents(number, 0.0, pulse, pulse.sum(axis=1) * dt, 0))
    job.write_waveforms(
        source,
        target,
        named_chain("Termination50"),
        planar_circuit("top", 1e-12),
        seed,
        None,
        pulse_edge=["rising"],
        pre_window_s=2 * dt,
        post_window_s=3 * dt,
    )
    return target


def test_parallel_events_keep_input_order_and_seeded_noise(tmp_path, monkeypatch):
    events = [(7, 1e-6), (2, -2e-6), (9, 0.0), (4, 1e-6)]
    main = current_thread()
    second = Event()
    pools = []
    append = job._append_waveforms_to_file

    def pool(max_workers):
        pools.append(max_workers)
        return ThreadPoolExecutor(max_workers=max_workers)

    def solve(chain, electrodes, dt, currents, circuit, cable, *, compress_zeros):
        # Force the negative pulse ahead of the first pulse.
        if parallel:
            if currents.min() < 0:
                second.set()
            else:
                assert second.wait(timeout=5)
        return 50 * currents

    def write(*args, **kwargs):
        assert current_thread() is main
        return append(*args, **kwargs)

    monkeypatch.setattr(process, "available_cpus", lambda: 5)
    monkeypatch.setattr(job, "ThreadPoolExecutor", pool, raising=False)
    monkeypatch.setattr(job, "solve", solve)
    monkeypatch.setattr(job, "_append_waveforms_to_file", write)
    # the charge injected for the ENC is solved before the events
    monkeypatch.setattr(job, "_injected", lambda *args: (0.0, 1.0))
    monkeypatch.setattr(
        job,
        "noise_spectra",
        lambda chain, circuit, low, high: (
            np.array([low, high]),
            np.full((1, 2), 1e-10),
        ),
    )
    parallel = False
    monkeypatch.setenv(process.LOCAL_WORKERS_ENV, "5")
    serial = _write(tmp_path, "serial", events, seed=17)
    monkeypatch.setenv(process.LOCAL_WORKERS_ENV, "2")
    _write(tmp_path, "one", events[:1])
    assert not pools
    parallel = True
    with patch.object(job, "band_power", wraps=job.band_power) as integrate:
        concurrent = _write(tmp_path, "parallel", events, seed=17)
    integrate.assert_called_once()
    assert pools == [2]
    written = read_waveforms(concurrent).events
    assert [e.event for e in written] == [7, 2, 9, 4]
    assert written[2].voltage.shape == (0, 8)
    assert not np.array_equal(written[0].voltage, written[3].voltage)
    with h5py.File(serial) as old, h5py.File(concurrent) as new:
        assert set(old) == set(new)
        for key in old:
            assert old[key][()].tobytes() == new[key][()].tobytes()


@pytest.mark.parametrize("dt,count", [(5e-12, 20000), (10e-12, 10000), (3e-12, 33333)])
def test_one_window_covers_the_longest_event_without_moving_the_pulse(
    tmp_path, monkeypatch, dt, count
):
    source, target = tmp_path / "current.h5", tmp_path / "readout.h5"
    with CurrentsWriter(source, ["top"], dt) as writer:
        for i, bins in enumerate((7, round(94.585e-9 / dt) - 5, 0)):
            current = np.zeros((1, bins))
            current[:, :1] = 1e-6
            writer.append(
                EventCurrents(i, i * dt, current, current.sum(axis=1) * dt, 0)
            )
    monkeypatch.setattr(job, "solve", lambda *args, **kwargs: 50 * args[3])
    job.write_waveforms(
        source,
        target,
        named_chain("Termination50"),
        planar_circuit("top", 1e-12),
        None,
        None,
        pulse_edge=["rising"],
        pre_window_s=2 * dt,
        post_window_s=3 * dt,
    )
    result = read_waveforms(target)
    assert result.pre_window == 2 * dt
    assert len(result.events) == 3
    for i, event in enumerate(result.events):
        assert event.t0 == (i - 2) * dt
        assert event.voltage.shape == (int(i != 2), count)
        if i != 2:
            expected = np.zeros(count)
            expected[2] = 50 * 1e-6
            np.testing.assert_array_equal(event.voltage[0], expected)


def test_readout_caps_concurrent_events_at_four_on_large_hosts(tmp_path, monkeypatch):
    monkeypatch.setattr(process, "available_cpus", lambda: 64)
    monkeypatch.delenv(process.LOCAL_WORKERS_ENV, raising=False)
    monkeypatch.setattr(job, "solve", lambda *args, **kwargs: 50 * args[3])
    events = [(i, (i + 1) * 1e-6) for i in range(6)]
    with patch.object(job, "ThreadPoolExecutor", wraps=ThreadPoolExecutor) as pool:
        path = _write(tmp_path, "large", events)
    pool.assert_called_once_with(max_workers=4)
    records = read_waveforms(path).events
    assert [r.voltage.max() for r in records] == pytest.approx(
        [50 * amps for _, amps in events]
    )


def test_failed_solve_stops_writing_at_its_event(tmp_path, monkeypatch):
    def solve(chain, electrodes, dt, currents, circuit, cable, *, compress_zeros):
        if currents.min() < 0:
            raise RuntimeError("transient failed")
        return 50 * currents

    monkeypatch.setattr(job, "solve", solve)
    monkeypatch.setattr(process, "available_cpus", lambda: 2)
    monkeypatch.delenv(process.LOCAL_WORKERS_ENV, raising=False)
    with pytest.raises(RuntimeError, match="transient failed"):
        _write(tmp_path, "error", [(3, 1e-6), (5, -1e-6), (8, 2e-6)])
    saved = read_waveforms(tmp_path / "error.readout.h5")
    assert [e.event for e in saved.events] == [3]
    assert saved.events[0].voltage.max() == pytest.approx(50e-6)


@pytest.mark.ngspice
def test_parallel_ngspice_replays_both_polarities_with_noise(tmp_path, monkeypatch):
    events = [(4, 1e-3), (8, -1e-3), (12, 0.0), (16, 1e-3)]
    monkeypatch.setattr(process, "available_cpus", lambda: 2)
    monkeypatch.setenv(process.LOCAL_WORKERS_ENV, "2")
    serial = read_waveforms(_write(tmp_path, "serial", events, seed=23))
    monkeypatch.delenv(process.LOCAL_WORKERS_ENV)
    parallel = read_waveforms(_write(tmp_path, "parallel", events, seed=23))
    assert parallel.events[0].voltage.max() > 1e-3
    assert parallel.events[1].voltage.min() < -1e-3
    for old, new in zip(serial.events, parallel.events, strict=True):
        assert (new.event, new.t0, new.electrodes) == (
            old.event,
            old.t0,
            old.electrodes,
        )
        assert new.voltage.tobytes() == old.voltage.tobytes()


def test_six_distinct_20k_spectra_across_four_threads_build_once_each(
    tmp_path, monkeypatch
):
    from raser.core.field.device_circuit import DeviceCircuit

    dt = 5e-12
    n_channels = 6
    names = [f"ch{i}" for i in range(n_channels)]
    source = tmp_path / "six_ch.current.h5"
    with CurrentsWriter(source, names, dt) as writer:
        # 20,000 bins (100 ns at 5 ps) with 4 events activating all 6 channels.
        for ev in range(4):
            current = np.zeros((n_channels, 19995), dtype=np.float64)
            current[:, 10] = 1e-6
            writer.append(EventCurrents(ev, 0.0, current, current.sum(axis=1) * dt, 0))

    circuit = DeviceCircuit(
        lines=(),
        sources={name: (name, "0") for name in names},
        outputs={name: name for name in names},
        alike=(),
    )
    freqs = np.geomspace(1e3, 0.5 / dt, 200)
    densities = np.array(
        [
            (1.0 + 0.1 * ch)
            * 1e-8
            * np.sqrt(1.0 + (1e6 * (ch + 1)) / freqs)
            / np.sqrt(1.0 + (freqs / (3e9 + 0.5e9 * ch)) ** 2)
            for ch in range(n_channels)
        ]
    )

    monkeypatch.setattr(process, "available_cpus", lambda: 8)
    monkeypatch.delenv(process.LOCAL_WORKERS_ENV, raising=False)
    monkeypatch.setattr(job, "solve", lambda *args, **kwargs: 50.0 * args[3])
    monkeypatch.setattr(
        job, "noise_spectra", lambda chain, circ, low, high: (freqs, densities)
    )

    par_out = tmp_path / "par.readout.h5"
    with patch.object(
        job, "prepare_noise_plan", wraps=job.prepare_noise_plan
    ) as build_plan:
        job.write_waveforms(
            source,
            par_out,
            named_chain("Termination50"),
            circuit,
            41,
            None,
            pulse_edge=["rising"] * n_channels,
            pre_window_s=2 * dt,
            post_window_s=3 * dt,
        )
    assert build_plan.call_count == n_channels

    monkeypatch.setenv(process.LOCAL_WORKERS_ENV, "8")
    ser_out = tmp_path / "ser.readout.h5"
    with patch.object(
        job, "prepare_noise_plan", wraps=job.prepare_noise_plan
    ) as build_plan_ser:
        job.write_waveforms(
            source,
            ser_out,
            named_chain("Termination50"),
            circuit,
            41,
            None,
            pulse_edge=["rising"] * n_channels,
            pre_window_s=2 * dt,
            post_window_s=3 * dt,
        )
    assert build_plan_ser.call_count == n_channels

    par_wf = read_waveforms(par_out)
    ser_wf = read_waveforms(ser_out)
    assert len(par_wf.events) == 4
    for a, b in zip(par_wf.events, ser_wf.events, strict=True):
        assert a.voltage.shape == (n_channels, 20000)
        np.testing.assert_array_equal(a.voltage, b.voltage)
