"""Run bandwidth filtering, sampling, and quantisation for a readout file."""

import math
import struct
import tempfile
import threading
from collections import deque
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from typing import IO

import h5py
import numpy as np

from raser.core.readout.waveforms import (
    EventWaveforms,
    read_noise_spectra,
    read_waveforms,
    read_windows,
)
from raser.supports import process

from .bandwidth import bandlimited_interpolate, filter_waveform
from .digital_waveforms import (
    DigitizedWriter,
    DigitizerFileSettings,
    EventDigitized,
)
from .draw import RecordWindow, draw_adc_code, draw_samples
from .noise_only import (
    baseline_rms,
    noise_statistics,
    noise_volts,
    prepare_sampled_power,
)
from .quantize import quantize, to_volts
from .range_from_waveforms import range_from_waveforms
from .sampling import device_of, sample, sample_count
from .settings import DigitizerSettings


def _workers(events):
    # Interpolation can hold two complex arrays of 5M entries (~153 MiB)
    # plus the waveform buffers and the queued results.
    return process.worker_budget(len(events) // 16, mem_per_worker_bytes=192 * 2**20)


def _in_order(items, fn, workers):
    """Bound outstanding work and surface exceptions in input order."""
    if workers <= 1:
        for item in items:
            yield fn(item)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending: deque[Future] = deque()
        try:
            for item in items:
                if len(pending) == 2 * workers:
                    yield pending.popleft().result()
                pending.append(pool.submit(fn, item))
            while pending:
                yield pending.popleft().result()
        finally:
            for future in pending:
                future.cancel()


def _check_count(event, dt, period):
    """Count complete sampling periods in the original window."""
    bins = event.voltage.shape[1]
    count = sample_count(bins, dt, period)
    if count < 2:
        raise ValueError(
            f"event {event.event} has {count} sampling points; its waveform of "
            f"{bins * dt} s with sampling period {period} s needs at least 2"
        )
    return count


@dataclass(frozen=True)
class DigitizerRange:
    """The one range a scan point writes into every job's digitizer file."""

    full_scale_V: float
    offset_V: float
    lower_V: float
    upper_V: float
    beyond: int
    events_seen: int
    range_from: str  # "waveforms" or "none"


@dataclass(frozen=True)
class DonorWindows:
    """Pre-computed donor window metadata for missed events of another position."""

    dt: float
    event: np.ndarray
    t0: np.ndarray
    count: np.ndarray


def _read_donor_windows(source):
    if isinstance(source, DonorWindows):
        return source.dt, source.event, source.t0, source.count
    return read_windows(source)


_SampledPower = Callable[[np.ndarray], np.ndarray]
_SpoolRow = tuple[int, np.ndarray, np.ndarray, np.ndarray]
_SamplePlot = tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[str]]


class _NoisePowerCache:
    """Cache folded noise-power integrators per electrode, sharing equal spectra."""

    def __init__(self, spectra, settings: DigitizerSettings):
        self._lock = threading.Lock()
        self._spectra = spectra
        self._settings = settings
        self._by_place: dict[int, _SampledPower] = {}
        self._by_density: dict[bytes, _SampledPower] = {}

    def for_place(self, place: int) -> _SampledPower:
        with self._lock:
            cached = self._by_place.get(place)
            if cached is None:
                frequencies, densities = self._spectra
                density = densities[place]
                key = np.asarray(density, dtype=np.float64).tobytes()
                cached = self._by_density.get(key)
                if cached is None:
                    cached = prepare_sampled_power(
                        frequencies,
                        density,
                        self._settings.response,
                        self._settings.bandwidth_hz,
                    )
                    self._by_density[key] = cached
                self._by_place[place] = cached
            return cached


def _write_spool_row(
    stream: IO[bytes],
    event_number: int,
    starts: np.ndarray,
    noise_flags: np.ndarray,
    values: np.ndarray,
) -> None:
    stream.write(struct.pack("<qq", int(event_number), int(values.shape[1])))
    stream.write(np.ascontiguousarray(starts, dtype=np.float64).tobytes())
    stream.write(np.ascontiguousarray(noise_flags, dtype=bool).tobytes())
    stream.write(np.ascontiguousarray(values, dtype=np.float64).tobytes())


def _read_spool_array(
    stream: IO[bytes],
    shape: tuple[int, ...],
    dtype: type[np.generic],
) -> np.ndarray:
    dt = np.dtype(dtype)
    nbytes = int(np.prod(shape, dtype=np.int64)) * dt.itemsize
    raw = stream.read(nbytes)
    if len(raw) != nbytes:
        raise EOFError("short ADC spool record")
    return np.frombuffer(raw, dtype=dt).reshape(shape).copy()


def _consume_spool(
    stream: IO[bytes], n_electrodes: int
) -> Generator[_SpoolRow, None, None]:
    """Yield stored (event, starts, noise_flags, values) rows, closing on exit."""
    try:
        while True:
            head = stream.read(16)
            if not head:
                break
            if len(head) != 16:
                raise EOFError("short ADC spool header")
            number, count = struct.unpack("<qq", head)
            starts = _read_spool_array(stream, (n_electrodes,), np.float64)
            flags = _read_spool_array(stream, (n_electrodes,), np.bool_)
            values = _read_spool_array(stream, (n_electrodes, count), np.float64)
            yield number, starts, flags, values
    finally:
        stream.close()


def _close_spool(spool: dict[str, IO[bytes]] | None) -> None:
    if not spool:
        return
    streams = list(spool.values())
    spool.clear()
    for stream in streams:
        stream.close()


def _sample_event_all(event, dt, readout, settings, seed, spectra, sampled_cache):
    """Sample all electrodes of one event (stored traces + pure-noise channels).

    Returns ``(places, starts, noise_flags, values)`` ordered by electrode index
    ``0..len(readout.electrodes)-1``; ``values`` has shape ``(n_electrodes, count)``.
    """
    places = [readout.electrodes.index(name) for name in event.electrodes]

    def rng_device(device, e=event.event):
        return np.random.default_rng([seed, e, 0, device])

    def rng_electrode(place, e=event.event):
        return np.random.default_rng([seed, e, 1, place])

    count = _check_count(event, dt, settings.period_s)
    n_electrodes = len(readout.electrodes)
    starts = np.empty(n_electrodes, dtype=np.float64)
    noise_flags = np.ones(n_electrodes, dtype=bool)
    values = np.empty((n_electrodes, count), dtype=np.float64)
    phase_by_device: dict[int, float] = {}
    if places:
        phase, sampled = sample(
            event.voltage, dt, places, settings, rng_device, rng_electrode
        )
        starts[places] = event.t0 + phase
        values[places] = sampled
        noise_flags[places] = False
        phase_by_device = {
            device_of(place, settings.channels): float(phase[row])
            for row, place in enumerate(places)
        }
    for place in np.flatnonzero(noise_flags):
        place_i = int(place)
        device = device_of(place_i, settings.channels)
        if device not in phase_by_device:
            phase_by_device[device] = float(
                rng_device(device).uniform(0.0, settings.period_s)
            )
        starts[place_i] = event.t0 + phase_by_device[device]
        generator = np.random.default_rng([seed, event.event, 2, place_i])
        values[place_i] = noise_volts(
            sampled_cache.for_place(place_i), count, settings.period_s, generator
        )
    return places, starts, noise_flags, values


def _read_inputs(readout_path, others, force_noise_stats=False):
    readout = read_waveforms(readout_path)
    events = _events(readout, [_read_donor_windows(path) for path in others])
    drawn = any(len(event.electrodes) < len(readout.electrodes) for event, _ in events)
    spectra = (
        read_noise_spectra(readout_path)
        if (drawn or (force_noise_stats and bool(events)))
        else None
    )
    return readout, events, spectra


def range_from_readout_files(
    readout_paths,
    settings: DigitizerSettings,
    seeds,
    *,
    same_job=False,
    others_per_file=None,
    spool: dict[str, IO[bytes]] | None = None,
):
    """Set one range from the events of the readout files ``readout_paths``,
    each sampled with its seed of ``seeds`` (including pure-noise channels and
    missed-event noise windows from ``others_per_file``, aligned 1-to-1 with
    ``readout_paths``).

    The generators are seeded as in the main loop, so the samples taken here
    are the ones written afterwards (and optionally streamed into ``spool`` for
    single-pass reuse). With ``same_job`` the files are the positions of one
    job: an event is one, whichever positions hold it, and its maximum and
    minimum are taken over all of them. Files without any sampled electrode
    return ``range_from="none"`` and NaN bounds."""
    readout_paths = list(readout_paths)
    seeds = list(seeds)
    if settings.ideal:
        raise ValueError("an ideal digitizer has no finite range")
    if not readout_paths:
        raise ValueError("there is no readout file to set the range from")
    if len(readout_paths) != len(seeds):
        raise ValueError("each readout file needs one seed")
    for seed in seeds:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed must be an integer")
    if others_per_file is None:
        others_list: list[tuple[object, ...]] = [() for _ in readout_paths]
    else:
        others_list = [tuple(item) for item in others_per_file]
        if len(others_list) != len(readout_paths):
            raise ValueError("each readout file needs one others list")

    def inputs():
        for readout_path, seed, pos_others in zip(
            readout_paths, seeds, others_list, strict=True
        ):
            readout, events, spectra = _read_inputs(readout_path, pos_others)
            yield readout_path, seed, readout, events, spectra

    return _range_from_inputs(inputs(), settings, same_job, spool)


def _range_from_inputs(inputs, settings, same_job, spool):
    """Sample each prepared readout once, optionally keeping its samples on disk."""
    extrema: dict[int, tuple[float, float]] = {}
    try:
        for readout_path, seed, readout, events, spectra in inputs:
            sampled_cache = _NoisePowerCache(spectra, settings)
            spool_key = str(readout_path)
            stream: IO[bytes] | None = None
            if spool is not None and readout.electrodes:
                if spool_key in spool:
                    raise ValueError(f"{spool_key}: already spooled")
                stream = tempfile.TemporaryFile()
                spool[spool_key] = stream

            def sample_range(item):
                event, dt = item
                try:
                    _, starts, noise_flags, values = _sample_event_all(
                        event, dt, readout, settings, seed, spectra, sampled_cache
                    )
                except ValueError as error:
                    raise ValueError(f"{readout_path}: {error}") from error
                if not np.all(np.isfinite(values)):
                    raise ValueError(
                        f"{readout_path}: event {event.event} has a sample that is not finite"
                    )
                return event.event, starts, noise_flags, values

            with closing(_in_order(events, sample_range, _workers(events))) as results:
                for number, starts, noise_flags, values in results:
                    if not values.size:
                        continue
                    key = number if same_job else len(extrema)
                    high, low = extrema.get(key, (-np.inf, np.inf))
                    extrema[key] = (
                        max(high, float(values.max())),
                        min(low, float(values.min())),
                    )
                    if stream is not None:
                        _write_spool_row(stream, number, starts, noise_flags, values)
            if stream is not None:
                stream.flush()
                stream.seek(0)
        if not extrema:
            _close_spool(spool)
            return DigitizerRange(
                float("nan"), float("nan"), float("nan"), float("nan"), 0, 0, "none"
            )
        maxima, minima = zip(*extrema.values(), strict=True)
        full_scale_V, offset_V, lower, upper, beyond = range_from_waveforms(
            np.asarray(maxima, dtype=np.float64),
            np.asarray(minima, dtype=np.float64),
            settings.bits,
            full_scale_key=settings.full_scale_key,
            offset_key=settings.offset_key,
        )
        return DigitizerRange(
            full_scale_V, offset_V, lower, upper, beyond, len(maxima), "waveforms"
        )
    except BaseException:
        _close_spool(spool)
        raise


def _write_ideal(
    digitizer_path,
    readout,
    events,
    settings: DigitizerSettings,
    device_name,
    seed,
    plots,
    plot_path,
    spectra,
):
    """Write the waveforms an ideal oscilloscope records: no range limit, no
    quantisation, and no bandwidth limit. Without a sampling rate the readout
    bins pass through; with one they are resampled without jitter or phase."""
    period = (
        float(readout.dt) if settings.sampling_rate_GSps is None else settings.period_s
    )
    attributes = DigitizerFileSettings.from_settings(
        settings,
        device_name,
        readout.pre_window,
        "ideal",
        0,
        sampling_period=period,
    )
    window = RecordWindow(readout.dt)
    drawn: list[_SamplePlot] = []
    sampled_cache = _NoisePowerCache(spectra, settings)

    def sample_ideal(item):
        event, dt = item
        places = [readout.electrodes.index(name) for name in event.electrodes]
        count = _check_count(event, dt, period)
        if not places:
            traces = np.empty((0, count))
        elif settings.sampling_rate_GSps is None:
            traces = np.asarray(event.voltage, dtype=np.float64)
        else:
            times = (np.arange(count, dtype=np.float64) + 0.5) * period
            traces = bandlimited_interpolate(
                event.voltage, readout.dt, "none", None, times
            )
        if not np.all(np.isfinite(traces)):
            raise ValueError(f"event {event.event} has a voltage that is not finite")
        start = event.t0 + 0.5 * period
        stored_places = list(places)
        stored_traces = [traces[row] for row in range(traces.shape[0])]
        stored_clipped = [0] * len(stored_places)
        stored_t0 = [start] * len(stored_places)
        stored_noise = [False] * len(stored_places)
        requested = [
            place for place in range(len(readout.electrodes)) if place not in places
        ]
        for place in requested:
            generator = np.random.default_rng([seed, event.event, 2, place])
            values = noise_volts(
                sampled_cache.for_place(place), count, period, generator
            )
            stored_places.append(place)
            stored_traces.append(values)
            stored_clipped.append(0)
            stored_t0.append(start)
            stored_noise.append(True)
        if requested:
            order = np.argsort(stored_places)
            stored_places = [stored_places[index] for index in order]
            stored_traces = [stored_traces[index] for index in order]
            stored_clipped = [stored_clipped[index] for index in order]
            stored_t0 = [stored_t0[index] for index in order]
            stored_noise = [stored_noise[index] for index in order]
        if stored_places:
            voltage = np.asarray(stored_traces, dtype=np.float64).reshape(
                len(stored_places), count
            )
            clipped = np.asarray(stored_clipped, dtype=np.int64)
            starts = np.asarray(stored_t0, dtype=np.float64)
            noise_flags = np.asarray(stored_noise, dtype=bool)
            names = [readout.electrodes[place] for place in stored_places]
        else:
            voltage = np.empty((0, count), dtype=np.float64)
            clipped = np.empty(0, dtype=np.int64)
            starts = np.empty(0, dtype=np.float64)
            noise_flags = np.empty(0, dtype=bool)
            names = []
        row = EventDigitized(
            event.event, None, clipped, starts, names, noise_flags, voltage
        )
        return event, places, stored_places, row

    with (
        DigitizedWriter(
            digitizer_path, readout.electrodes, attributes, readout.pulse_edge
        ) as writer,
        closing(_in_order(events, sample_ideal, _workers(events))) as results,
    ):
        writer.create(overwrite=True)
        for event, places, stored_places, record in results:
            writer.append(record)
            if plots > 0 and places:
                window.add(event.t0, event.voltage.shape[1])
            if len(drawn) < plots and places:
                rows = np.flatnonzero(~record.noise_only)
                voltage = record.voltage
                count = voltage.shape[1]
                bin_times = (
                    event.t0 + (np.arange(event.voltage.shape[1]) + 0.5) * readout.dt
                )
                drawn.append(
                    (
                        event.event,
                        bin_times,
                        event.voltage[
                            [places.index(stored_places[row]) for row in rows]
                        ],
                        record.t0[rows, None] + np.arange(count)[None, :] * period,
                        voltage[rows],
                        [record.electrodes[row] for row in rows],
                    )
                )
    # one time window for the figures of the node, known after its last event
    limits = window.limits()
    for figure in drawn:
        draw_samples(plot_path, *figure, window_s=limits)


def write_digitized(
    readout_path,
    digitizer_path,
    settings: DigitizerSettings,
    device_name,
    seed,
    plots,
    plot_path,
    resolved_range=None,
    others=(),
    *,
    _spool: dict[str, IO[bytes]] | None = None,
    force_noise_stats: bool = False,
    extra_noise_counts: tuple[int, ...] = (),
):
    """Write all readout events to a new sparse digitizer file.

    ``seed`` is an integer. ``plots`` is the number of ``samples`` figures;
    ``plots > 0`` also draws ``adc_code``. ``resolved_range`` is the one range of
    the scan point, from ``range_from_readout_files``; without it the range is
    set from this file.

    Every electrode the readout file did not store in an event is written as
    a window of pure noise, drawn from the noise spectrum of the electrode in
    the file (``read_noise_spectra``). ``others`` are the readout files of the
    other positions of the job: an event one of them holds and this file does
    not is written too, in event order, with every electrode pure noise and
    the window it has at the first of ``others`` that holds it. The file gets
    the attributes noise_rms_V of ``noise_statistics``, one per electrode,
    noise_count, the window lengths [samples] of the file (augmented with any
    ``extra_noise_counts`` from pre-screened donor windows), and
    noise_correlation, one row per length and one column per electrode, and
    noise_baseline_rms_V of ``baseline_rms``, the same shape, over the
    baseline of the reconstruction (the samples of pre_window). The spectra are
    read only where noise is drawn, or when ``force_noise_stats`` is true and
    at least one event is written; a file whose events stored every electrode
    and hold every event of ``others``, as one without noise, is written
    without them and without those attributes.
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    readout, events, spectra = _read_inputs(readout_path, others, force_noise_stats)
    _write(
        readout_path,
        readout,
        events,
        digitizer_path,
        settings,
        device_name,
        seed,
        plots,
        plot_path,
        spectra,
        resolved_range,
        spool=_spool,
    )
    if spectra is None:
        return
    period = (
        readout.dt
        if settings.ideal and settings.sampling_rate_GSps is None
        else settings.period_s
    )
    with h5py.File(digitizer_path, "a") as file:
        counts = np.unique(file["count"][()])
        if extra_noise_counts:
            counts = np.unique(
                np.concatenate(
                    [counts, np.asarray(tuple(extra_noise_counts), dtype=np.int64)]
                )
            )
        sigma, correlation = noise_statistics(
            spectra[0], spectra[1], settings, period, counts
        )
        file.attrs["noise_rms_V"] = sigma
        file.attrs["noise_count"] = counts
        file.attrs["noise_correlation"] = correlation
        baseline = math.floor(readout.pre_window / period * (1 + 1e-12))
        file.attrs["noise_baseline_rms_V"] = baseline_rms(
            spectra[0], spectra[1], settings, period, counts, baseline
        )


def _events(readout, others):
    """Keep the original bin width of each event, including the first
    donor's window for an event missed by this position."""
    events = [(event, readout.dt) for event in readout.events]
    have = {event.event for event, _ in events}
    for dt, numbers, starts, counts in others:
        for number, start, bins in zip(numbers, starts, counts, strict=True):
            if number not in have:
                event = EventWaveforms(
                    int(number), float(start), np.empty((0, bins)), []
                )
                events.append((event, dt))
                have.add(number)
    return sorted(events, key=lambda pair: pair[0].event)


def _write(
    readout_path,
    readout,
    events,
    digitizer_path,
    settings,
    device_name,
    seed,
    plots,
    plot_path,
    spectra,
    resolved_range,
    *,
    spool: dict[str, IO[bytes]] | None = None,
):
    """write_digitized for the events of ``readout``."""
    if settings.ideal:
        if resolved_range is not None:
            raise ValueError("an ideal digitizer has no finite range")
        _write_ideal(
            digitizer_path,
            readout,
            events,
            settings,
            device_name,
            seed,
            plots,
            plot_path,
            spectra,
        )
        return
    range_from = "config"
    range_beyond = 0
    local_spool: dict[str, IO[bytes]] | None = None
    if resolved_range is None and settings.full_scale_V is None:
        local_spool = {}
        try:
            resolved_range = _range_from_inputs(
                [(readout_path, seed, readout, events, spectra)],
                settings,
                same_job=False,
                spool=local_spool,
            )
        except ValueError as error:
            prefix = f"{readout_path}: "
            if str(error).startswith(prefix):
                raise
            raise ValueError(f"{prefix}{error}") from error
        spool = local_spool
    try:
        if local_spool is not None and resolved_range is not None:
            if resolved_range.range_from == "none":
                print(f"{digitizer_path}: no waveform, the range stays unset")
            else:
                print(
                    f"{digitizer_path}: range from the waveforms: {resolved_range.lower_V:.4g} V to "
                    f"{resolved_range.upper_V:.4g} V; {resolved_range.beyond} of {resolved_range.events_seen} events go beyond it"
                )
        if resolved_range is not None:
            if settings.full_scale_V is not None:
                raise ValueError("a resolved range needs digitizer.full_scale_V null")
            range_from = resolved_range.range_from
            range_beyond = resolved_range.beyond
            if range_from != "none":
                settings = replace(
                    settings,
                    full_scale_V=resolved_range.full_scale_V,
                    offset_V=resolved_range.offset_V,
                )
        attributes = DigitizerFileSettings.from_settings(
            settings, device_name, readout.pre_window, range_from, range_beyond
        )
        window = RecordWindow(readout.dt)
        drawn: list[_SamplePlot] = []
        all_codes = []
        sampled_cache = _NoisePowerCache(spectra, settings)
        spool_key = str(readout_path)
        n_electrodes = len(readout.electrodes)
        stream = (
            spool.pop(spool_key, None)
            if spool is not None and n_electrodes and range_from != "none"
            else None
        )
        spooled_iter = (
            _consume_spool(stream, n_electrodes) if stream is not None else None
        )

        def digitize(item):
            event, dt = item
            places = [readout.electrodes.index(name) for name in event.electrodes]
            if range_from == "none" and len(places) < n_electrodes:
                raise ValueError(
                    "noise-only electrodes need a range; give digitizer.full_scale_V "
                    "and digitizer.offset_V"
                )
            if spooled_iter is not None:
                try:
                    ev_num, starts, noise_flags, values = next(spooled_iter)
                except StopIteration as error:
                    raise ValueError(
                        f"{readout_path}: spooled rows ended before event {event.event}"
                    ) from error
                if ev_num != event.event:
                    raise ValueError(
                        f"{readout_path}: spooled event {ev_num} does not match {event.event}"
                    )
            else:
                _, starts, noise_flags, values = _sample_event_all(
                    event, dt, readout, settings, seed, spectra, sampled_cache
                )
            if n_electrodes:
                codes, clipped = quantize(values, settings)
                names = list(readout.electrodes)
            else:
                count = _check_count(event, dt, settings.period_s)
                codes = np.empty((0, count), dtype=np.int16)
                clipped = np.empty(0, dtype=np.int64)
                starts = np.empty(0, dtype=np.float64)
                noise_flags = np.empty(0, dtype=bool)
                names = []
            return (
                event,
                places,
                EventDigitized(event.event, codes, clipped, starts, names, noise_flags),
            )

        workers = 1 if spooled_iter is not None else _workers(events)
        try:
            with (
                DigitizedWriter(
                    digitizer_path, readout.electrodes, attributes, readout.pulse_edge
                ) as writer,
                closing(_in_order(events, digitize, workers)) as results,
            ):
                writer.create(overwrite=True)
                for event, places, record in results:
                    writer.append(record)
                    codes = record.code
                    if plots > 0:
                        all_codes.append(codes)
                        if places:
                            window.add(event.t0, event.voltage.shape[1])
                    if len(drawn) < plots and places:
                        filtered = filter_waveform(
                            event.voltage,
                            readout.dt,
                            settings.response,
                            settings.bandwidth_hz,
                        )
                        rows = np.flatnonzero(~record.noise_only)
                        bin_times = (
                            event.t0 + (np.arange(filtered.shape[1]) + 0.5) * readout.dt
                        )
                        drawn.append(
                            (
                                event.event,
                                bin_times,
                                filtered[[places.index(row) for row in rows]],
                                record.t0[rows, None]
                                + np.arange(codes.shape[1])[None, :]
                                * settings.period_s,
                                to_volts(
                                    codes[rows],
                                    settings.bits,
                                    settings.lsb_V,
                                    settings.offset_V,
                                ),
                                [record.electrodes[row] for row in rows],
                            )
                        )
                if spooled_iter is not None and next(spooled_iter, None) is not None:
                    raise ValueError(
                        f"{readout_path}: spooled rows exceed readout events"
                    )
        finally:
            if spooled_iter is not None:
                spooled_iter.close()
            # A generator closed before its first next() never runs its finally.
            if stream is not None and not stream.closed:
                stream.close()
        # one time window for the figures of the node, known after its last event
        limits = window.limits()
        for figure in drawn:
            draw_samples(plot_path, *figure, window_s=limits)
        if plots > 0 and n_electrodes:
            draw_adc_code(
                plot_path,
                [
                    np.concatenate(
                        [codes[place] for codes in all_codes] or [np.empty(0)]
                    )
                    for place in range(n_electrodes)
                ],
                [f"CH{place + 1}" for place in range(n_electrodes)],
                settings.bits,
            )
    finally:
        _close_spool(local_spool)
