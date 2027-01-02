"""Ordering, seeded sampling, and shared noise caches under concurrent use."""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from typing import IO

import h5py
import numpy as np
import pytest

from raser.core.digitizer import job, noise_only
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import (
    EventWaveforms,
    append_waveforms,
    write_noise_spectra,
)


def _settings(mode):
    if mode.startswith("ideal"):
        return DigitizerSettings.from_component(
            "ideal", {"ideal": True}, 16 if mode == "ideal-rate" else None, None, None
        )
    component = dict(
        channels=8,
        bits=10,
        max_sampling_rate_GSps=16,
        response="brickwall",
        bandwidth_GHz=6,
        aperture_jitter_ps=0.15,
    )
    scale, offset = (0.04, 0.0) if mode == "fixed" else (None, None)
    return DigitizerSettings.from_component("MXR608A", component, 16, scale, offset)


@pytest.fixture
def readout(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(
        os, "sched_getaffinity", lambda pid: set(range(4)), raising=False
    )
    monkeypatch.setattr(job.process, "available_memory_bytes", lambda: 8 * 2**30)
    for key in (
        "SLURM_CPUS_PER_TASK",
        "NSLOTS",
        "PBS_NP",
        "_CONDOR_JOB_AD",
        "RASER_LOCAL_WORKERS",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PYTHON_CPU_COUNT", "4")
    path = tmp_path / "readout.h5"
    for i in reversed(range(64)):
        n = 100 + i % 3
        voltage = np.sin(0.2 * np.arange(n) + 0.01 * i) * 0.03
        append_waveforms(
            path,
            ["a", "b"],
            50e-12,
            2e-9,
            EventWaveforms(i, 1e-12 * i, voltage[None, :], ["b"]),
            pulse_edge=["rising", "falling"],
        )
    write_noise_spectra(path, [1e3, 3e9, 10e9], np.array([[2e-8, 1e-8, 1e-9]] * 2))
    return path


def _same_bits(a, b):
    a, b = np.asarray(a), np.asarray(b)
    assert a.dtype == b.dtype and a.shape == b.shape
    if a.dtype.hasobject:
        assert np.array_equal(a, b)
    else:
        # Also compare the bit patterns of the unset ideal range (NaNs).
        assert a.tobytes() == b.tobytes()


@pytest.mark.parametrize("mode", ["fixed", "auto", "ideal", "ideal-rate"])
def test_parallel_sampling_is_bitwise_and_writes_in_order(
    readout, tmp_path, monkeypatch, mode
):
    settings = _settings(mode)
    main = threading.get_ident()
    sample = job.noise_volts
    append = job.DigitizedWriter.append

    def write(writer, record):
        assert threading.get_ident() == main
        append(writer, record)

    monkeypatch.setattr(job.DigitizedWriter, "append", write)
    donor = job.DonorWindows(50e-12, np.array([64]), np.array([0.0]), np.array([100]))
    for cpus in (1, 4):
        monkeypatch.setenv("PYTHON_CPU_COUNT", str(cpus))
        env = dict(os.environ)
        nice = os.getpriority(os.PRIO_PROCESS, 0)
        barrier = threading.Barrier(2, timeout=10)
        threads = []
        calls = count()

        def noise(*args):
            threads.append(threading.get_ident())
            if cpus > 1 and next(calls) < 2:
                barrier.wait()
            return sample(*args)

        monkeypatch.setattr(job, "noise_volts", noise)
        options = {}
        if mode == "auto":
            spool: dict[str, IO[bytes]] = {}
            resolved = job.range_from_readout_files(
                [readout], settings, [91], others_per_file=[[donor]], spool=spool
            )
            assert resolved.events_seen == 65
            stream = spool[str(readout)]
            options = dict(resolved_range=resolved, _spool=spool)
        job.write_digitized(
            readout,
            tmp_path / f"{cpus}.h5",
            settings,
            mode,
            91,
            0,
            None,
            others=(donor,),
            **options,
        )
        if mode == "auto":
            assert stream.closed and not spool
        assert len(threads) == 66
        if cpus == 1:
            assert set(threads) == {main}
        else:
            assert 2 <= len(set(threads)) <= 4 and main not in threads
        assert dict(os.environ) == env and os.getpriority(os.PRIO_PROCESS, 0) == nice
    with h5py.File(tmp_path / "1.h5") as a, h5py.File(tmp_path / "4.h5") as b:
        assert set(a) == set(b) and set(a.attrs) == set(b.attrs)
        for key in a:
            _same_bits(a[key][()], b[key][()])
        for key in a.attrs:
            _same_bits(a.attrs[key], b.attrs[key])
        assert np.array_equal(a["event"][:], np.arange(65))
        assert np.count_nonzero(a["noise_only"][:]) == 66
        if mode == "fixed":
            assert np.any(a["clipped"][:])
        else:
            assert not np.any(a["clipped"][:])
        if mode == "ideal":
            assert np.array_equal(
                a["voltage"][100:200], 0.03 * np.sin(0.2 * np.arange(100))
            )


def test_sampling_reports_first_failure_even_when_later_event_fails_first(
    readout, monkeypatch
):
    later = threading.Event()
    real = job._sample_event_all

    def fail(event, *args):
        if event.event == 0:
            assert later.wait(timeout=10)
            raise ValueError("first")
        if event.event == 1:
            later.set()
            raise ValueError("second")
        return real(event, *args)

    monkeypatch.setattr(job, "_sample_event_all", fail)
    spool: dict[str, IO[bytes]] = {}
    with pytest.raises(ValueError) as caught:
        job.range_from_readout_files([readout], _settings("auto"), [47], spool=spool)
    assert str(caught.value) == f"{readout}: first"
    assert not spool


def test_parallel_nonfinite_sample_reports_source_and_event(readout, monkeypatch):
    real = job._sample_event_all

    def invalid(event, *args):
        result = real(event, *args)
        if event.event == 3:
            result[-1][0, 0] = np.inf
        return result

    monkeypatch.setattr(job, "_sample_event_all", invalid)
    with pytest.raises(ValueError) as caught:
        job.range_from_readout_files([readout], _settings("auto"), [47])
    assert str(caught.value) == f"{readout}: event 3 has a sample that is not finite"


def test_short_and_nested_jobs_stay_serial(readout, monkeypatch):
    assert job._workers(range(31)) <= 1
    assert job._workers(range(32)) == 2
    monkeypatch.setenv("RASER_LOCAL_WORKERS", "2")
    assert job._workers(range(64)) == 2
    monkeypatch.setenv("RASER_LOCAL_WORKERS", "4")
    monkeypatch.setattr(
        job, "ThreadPoolExecutor", lambda **kw: pytest.fail("unexpected threads")
    )
    assert (
        job.range_from_readout_files([readout], _settings("auto"), [47]).events_seen
        == 64
    )


def test_shared_power_cache_survives_concurrent_evictions():
    frequencies = np.geomspace(1e3, 10e9, 100)
    density = np.linspace(2e-8, 1e-9, len(frequencies))
    settings = _settings("fixed")
    cache = job._NoisePowerCache((frequencies, np.stack([density] * 4)), settings)
    period = settings.period_s
    reference = noise_only.prepare_sampled_power(
        frequencies, density, settings.response, settings.bandwidth_hz
    )
    counts = list(range(4, 44))
    expected = {
        n: (
            reference.bin_power(n, period),
            noise_only.noise_volts(reference, n, period, np.random.default_rng(n)),
        )
        for n in counts
    }

    def draw(i):
        power = cache.for_place(i % 4)
        n = counts[(i // 4) % len(counts)]
        values = noise_only.noise_volts(power, n, period, np.random.default_rng(n))
        bins = power.bin_power(n, period)
        assert not bins.flags.writeable
        assert np.array_equal(bins, expected[n][0]) and np.array_equal(
            values, expected[n][1]
        )
        return power

    with ThreadPoolExecutor(max_workers=4) as pool:
        powers = list(pool.map(draw, range(320)))
    assert all(power is powers[0] for power in powers)
    assert (
        len(powers[0]._plans)
        == len(powers[0]._bin_powers)
        == noise_only._PLAN_CACHE_LIMIT
    )
