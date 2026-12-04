"""Run bandwidth filtering, sampling, and quantisation for a readout file."""

from dataclasses import dataclass, replace

import numpy as np

from raser.core.readout.waveforms import read_waveforms

from .bandwidth import bandlimited_interpolate, filter_waveform
from .digital_waveforms import (
    DigitizerFileSettings,
    EventDigitized,
    append_digitized,
    create_digitized,
)
from .draw import draw_codes, draw_samples
from .noise_only import noise_codes, noise_volts, prepare_sampled_power
from .quantize import quantize, to_volts
from .range_from_waveforms import range_from_waveforms
from .sampling import device_of, sample, sample_count
from .settings import DigitizerSettings


def _check_count(event, dt, settings: DigitizerSettings):
    """Return the sampling points of an event; refuse fewer than 2."""
    if settings.ideal and settings.sampling_rate_GSps is None:
        count = event.voltage.shape[1]
        if count < 2:
            raise ValueError(
                f"event {event.event} has {count} sampling points; its waveform of "
                f"{event.voltage.shape[1] * dt} s with the readout dt {dt} s needs "
                "at least 2"
            )
        return count
    count = sample_count(event.voltage.shape[1], dt, settings.period_s)
    if count < 2:
        raise ValueError(
            f"event {event.event} has {count} sampling points; its waveform of "
            f"{event.voltage.shape[1] * dt} s with sampling period "
            f"{settings.period_s} s needs at least 2"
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


def _sample_event(event, readout, settings, seed):
    """Sample one event as the main loop does; the same seeds give its samples."""
    places = [readout.electrodes.index(name) for name in event.electrodes]

    def rng_device(device, e=event.event):
        return np.random.default_rng([seed, e, 0, device])

    def rng_electrode(place, e=event.event):
        return np.random.default_rng([seed, e, 1, place])

    _, sampled = sample(
        event.voltage, readout.dt, places, settings, rng_device, rng_electrode
    )
    return places, sampled


def range_from_readout_files(readout_paths, settings: DigitizerSettings, seeds):
    """Set one range from every event of every job of a scan point.

    The generators are seeded as in the main loop, so the samples taken here
    are the ones written afterwards. A point with no event with an electrode
    returns ``range_from="none"`` and NaN bounds."""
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
    maxima = []
    minima = []
    for readout_path, seed in zip(readout_paths, seeds, strict=True):
        readout = read_waveforms(readout_path)
        for event in readout.events:
            try:
                _check_count(event, readout.dt, settings)
            except ValueError as error:
                raise ValueError(f"{readout_path}: {error}") from error
            if not event.electrodes:
                continue
            _, sampled = _sample_event(event, readout, settings, seed)
            if not np.all(np.isfinite(sampled)):
                raise ValueError(
                    f"{readout_path}: event {event.event} has a sample that is not finite"
                )
            maxima.append(float(sampled.max()))
            minima.append(float(sampled.min()))
    if not maxima:
        return DigitizerRange(
            float("nan"), float("nan"), float("nan"), float("nan"), 0, 0, "none"
        )
    full_scale_V, offset_V, lower, upper, beyond = range_from_waveforms(
        np.asarray(maxima, dtype=np.float64),
        np.asarray(minima, dtype=np.float64),
        settings.bits,
    )
    return DigitizerRange(
        full_scale_V, offset_V, lower, upper, beyond, len(maxima), "waveforms"
    )


def _noise_places(event, readout, stored_places, noise_only):
    """The noise-only requests of one event, checked against its stored rows."""
    requested = list(noise_only(event))
    seen = set()
    for place, _, _ in requested:
        place = int(place)
        if place < 0 or place >= len(readout.electrodes):
            raise ValueError(
                f"noise-only electrode place {place} is outside the electrodes"
            )
        if place in seen:
            raise ValueError(
                f"noise-only electrode place {place} occurs more than once"
            )
        seen.add(place)
        if place in stored_places:
            raise ValueError(
                f"electrode place {place} of event {event.event} is both in the "
                "readout file and noise-only"
            )
    return requested


def _write_ideal(
    digitizer_path,
    readout,
    settings: DigitizerSettings,
    device_name,
    seed,
    plots,
    plot_path,
    noise_only,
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
    create_digitized(digitizer_path, readout.electrodes, attributes, readout.pulse_edge)
    made_plots = 0
    sampled_cache = {}
    for event in readout.events:
        places = [readout.electrodes.index(name) for name in event.electrodes]
        count = _check_count(event, readout.dt, settings)
        if settings.sampling_rate_GSps is None:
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
        requested = _noise_places(event, readout, stored_places, noise_only)
        for place, frequencies_hz, density in requested:
            place = int(place)
            frequencies = np.asarray(frequencies_hz, dtype=np.float64)
            spectrum_density = np.asarray(density, dtype=np.float64)
            key = (
                frequencies.shape,
                frequencies.tobytes(),
                spectrum_density.shape,
                spectrum_density.tobytes(),
            )
            if key not in sampled_cache:
                sampled_cache[key] = prepare_sampled_power(
                    frequencies,
                    spectrum_density,
                    settings.response,
                    settings.bandwidth_hz,
                )
            generator = np.random.default_rng([seed, event.event, 2, place])
            values = noise_volts(sampled_cache[key], count, period, generator)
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
        append_digitized(
            digitizer_path,
            readout.electrodes,
            attributes,
            EventDigitized(
                event.event, None, clipped, starts, names, noise_flags, voltage
            ),
            readout.pulse_edge,
        )
        if made_plots < plots and places:
            rows = [row for row in range(len(names)) if not noise_flags[row]]
            bin_times = (
                event.t0 + (np.arange(event.voltage.shape[1]) + 0.5) * readout.dt
            )
            draw_samples(
                plot_path,
                event.event,
                bin_times,
                event.voltage[[places.index(stored_places[row]) for row in rows]],
                starts[rows, None] + np.arange(count)[None, :] * period,
                voltage[rows],
                [names[row] for row in rows],
            )
            made_plots += 1


def write_digitized(
    readout_path,
    digitizer_path,
    settings: DigitizerSettings,
    device_name,
    seed,
    plots,
    plot_path,
    noise_only,
    resolved_range=None,
):
    """Write all readout events to a new sparse digitizer file.

    ``seed`` is an integer. ``noise_only(event)`` returns, for one readout
    event, a list of ``(place, frequencies_hz, density)`` of the noise-only
    electrodes; it returns an empty list when there are none. ``plots`` is the
    number of ``samples`` figures; ``plots > 0`` also draws ``codes``.
    ``resolved_range`` is the one range of the scan point, from
    ``range_from_readout_files``; without it the range is set from this file.
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    readout = read_waveforms(readout_path)
    if settings.ideal:
        if resolved_range is not None:
            raise ValueError("an ideal digitizer has no finite range")
        _write_ideal(
            digitizer_path,
            readout,
            settings,
            device_name,
            seed,
            plots,
            plot_path,
            noise_only,
        )
        return
    range_from = "config"
    range_beyond = 0
    if resolved_range is not None:
        if settings.full_scale_V is not None:
            raise ValueError(
                "a resolved range needs digitizer.full_scale_V null"
            )
        settings = replace(
            settings,
            full_scale_V=resolved_range.full_scale_V,
            offset_V=resolved_range.offset_V,
        )
        range_from = resolved_range.range_from
        range_beyond = resolved_range.beyond
    elif settings.full_scale_V is None:
        found = range_from_readout_files([readout_path], settings, [seed])
        settings = replace(
            settings, full_scale_V=found.full_scale_V, offset_V=found.offset_V
        )
        range_from = found.range_from
        range_beyond = found.beyond
        if found.range_from == "none":
            print(f"{digitizer_path}: no waveform, the range stays unset")
        else:
            print(
                f"{digitizer_path}: range from the waveforms: {found.lower_V:.4g} V to "
                f"{found.upper_V:.4g} V; {found.beyond} of {found.events_seen} events go beyond it"
            )
    attributes = DigitizerFileSettings.from_settings(
        settings, device_name, readout.pre_window, range_from, range_beyond
    )
    create_digitized(digitizer_path, readout.electrodes, attributes, readout.pulse_edge)
    made_plots = 0
    all_codes = []
    sampled_cache = {}
    for event in readout.events:
        places = [readout.electrodes.index(name) for name in event.electrodes]

        def rng_device(device, e=event.event):
            return np.random.default_rng([seed, e, 0, device])

        def rng_electrode(place, e=event.event):
            return np.random.default_rng([seed, e, 1, place])

        count = _check_count(event, readout.dt, settings)
        phase, sampled = sample(
            event.voltage, readout.dt, places, settings, rng_device, rng_electrode
        )
        codes, clipped = quantize(sampled, settings)
        stored_places = list(places)
        stored_codes = [codes[row] for row in range(codes.shape[0])]
        stored_clipped = [int(value) for value in clipped]
        stored_t0 = [event.t0 + float(value) for value in phase]
        stored_noise = [False] * len(stored_places)
        requested = list(noise_only(event))
        if requested and range_from == "none":
            raise ValueError(
                "noise-only electrodes need a range; give digitizer.full_scale_V "
                "and digitizer.offset_V"
            )
        seen_noise = set()
        phase_by_device = {
            device_of(place, settings.channels): phase[row]
            for row, place in enumerate(places)
        }
        for place, frequencies_hz, density in requested:
            place = int(place)
            if place < 0 or place >= len(readout.electrodes):
                raise ValueError(
                    f"noise-only electrode place {place} is outside the electrodes"
                )
            if place in seen_noise:
                raise ValueError(
                    f"noise-only electrode place {place} occurs more than once"
                )
            seen_noise.add(place)
            if place in stored_places:
                raise ValueError(
                    f"electrode place {place} of event {event.event} is both in the readout file and noise-only"
                )
            device = device_of(place, settings.channels)
            if device not in phase_by_device:
                phase_by_device[device] = float(
                    rng_device(device).uniform(0.0, settings.period_s)
                )
            frequencies = np.asarray(frequencies_hz, dtype=np.float64)
            spectrum_density = np.asarray(density, dtype=np.float64)
            key = (
                frequencies.shape,
                frequencies.tobytes(),
                spectrum_density.shape,
                spectrum_density.tobytes(),
            )
            if key not in sampled_cache:
                sampled_cache[key] = prepare_sampled_power(
                    frequencies,
                    spectrum_density,
                    settings.response,
                    settings.bandwidth_hz,
                )
            generator = np.random.default_rng([seed, event.event, 2, place])
            noise_code, noise_clipped = noise_codes(
                sampled_cache[key], count, settings.period_s, settings, generator
            )
            stored_places.append(place)
            stored_codes.append(noise_code)
            stored_clipped.append(noise_clipped)
            stored_t0.append(event.t0 + phase_by_device[device])
            stored_noise.append(True)
        if requested:
            order = np.argsort(stored_places)
            stored_places = [stored_places[index] for index in order]
            stored_codes = [stored_codes[index] for index in order]
            stored_clipped = [stored_clipped[index] for index in order]
            stored_t0 = [stored_t0[index] for index in order]
            stored_noise = [stored_noise[index] for index in order]
        if stored_places:
            codes = np.asarray(stored_codes, dtype=np.int16).reshape(
                len(stored_places), count
            )
            clipped = np.asarray(stored_clipped, dtype=np.int64)
            starts = np.asarray(stored_t0, dtype=np.float64)
            noise_flags = np.asarray(stored_noise, dtype=bool)
            names = [readout.electrodes[place] for place in stored_places]
        else:
            codes = np.empty((0, count), dtype=np.int16)
            clipped = np.empty(0, dtype=np.int64)
            starts = np.empty(0, dtype=np.float64)
            noise_flags = np.empty(0, dtype=bool)
            names = []
        append_digitized(
            digitizer_path,
            readout.electrodes,
            attributes,
            EventDigitized(event.event, codes, clipped, starts, names, noise_flags),
            readout.pulse_edge,
        )
        all_codes.append(codes)
        if made_plots < plots and places:
            filtered = filter_waveform(
                event.voltage,
                readout.dt,
                settings.response,
                settings.bandwidth_hz,
            )
            rows = [row for row in range(len(names)) if not noise_flags[row]]
            bin_times = event.t0 + (np.arange(filtered.shape[1]) + 0.5) * readout.dt
            draw_samples(
                plot_path,
                event.event,
                bin_times,
                filtered[[places.index(stored_places[row]) for row in rows]],
                starts[rows, None]
                + np.arange(codes.shape[1])[None, :] * settings.period_s,
                to_volts(codes[rows], settings.bits, settings.lsb_V, settings.offset_V),
                [names[row] for row in rows],
            )
            made_plots += 1
    if plots > 0:
        draw_codes(
            plot_path,
            np.concatenate([c.ravel() for c in all_codes] or [np.empty(0)]),
            settings.bits,
        )


def write_digitized_point(
    readout_paths,
    digitizer_paths,
    settings: DigitizerSettings,
    device_name,
    seeds,
    plots,
    plot_paths,
    noise_only,
):
    """Write every job of one scan point with the same range.

    The range is set once from all readout files of the point and printed in
    one line, then every job writes the same ``lsb_V`` and ``offset_V``.
    Returns the resolved :class:`DigitizerRange`."""
    readout_paths = list(readout_paths)
    digitizer_paths = list(digitizer_paths)
    seeds = list(seeds)
    plot_paths = list(plot_paths)
    if not readout_paths:
        raise ValueError("there is no readout file to set the range from")
    if not (
        len(readout_paths) == len(digitizer_paths) == len(seeds) == len(plot_paths)
    ):
        raise ValueError(
            "readout_paths, digitizer_paths, seeds, and plot_paths must have "
            "the same length"
        )
    resolved = None
    if not settings.ideal and settings.full_scale_V is None:
        resolved = range_from_readout_files(readout_paths, settings, seeds)
        if resolved.range_from == "none":
            print("the scan point has no waveform, the range stays unset")
        else:
            print(
                f"the scan point: range from the waveforms: {resolved.lower_V:.4g} V to "
                f"{resolved.upper_V:.4g} V; {resolved.beyond} of {resolved.events_seen} "
                "events go beyond it"
            )
    for readout_path, digitizer_path, seed, plot_path in zip(
        readout_paths, digitizer_paths, seeds, plot_paths, strict=True
    ):
        write_digitized(
            readout_path,
            digitizer_path,
            settings,
            device_name,
            seed,
            plots,
            plot_path,
            noise_only,
            resolved_range=resolved,
        )
    return resolved
