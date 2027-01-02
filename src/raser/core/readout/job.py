"""The electronics stage of one job: from its currents file to its waveforms file."""

import dataclasses
import math
import os
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock

import h5py
import numpy as np

from raser.core.current.currents import EventCurrents, read_currents
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.supports import process
from raser.supports.steps import ceil_step

from .cable import inline_cables, max_inline_delay_s, subset_chain, through_cable
from .spectral_noise import (
    NoisePlan,
    band_power,
    fft_bin_edges,
    noise_from_bin_power,
    power_spectrum,
    prepare_noise_plan,
    total_noise,
)
from .spice import dc_outputs
from .spice import output_noise_spectrum
from .spice import solve
from .waveforms import EventWaveforms
from .waveforms import _append_waveforms_to_file
from .waveforms import _create_waveforms_in_file
from .waveforms import _validated_traces
from .waveforms import _write_enc_to_file
from .waveforms import _write_noise_spectra_to_file
from .window import PROBE_CHARGE_C

# the noise of the circuit is taken from here up to half the sampling
# frequency of the waveforms; what is slower is not in them
LOWEST_NOISE_HZ = 1e3


# an output whose largest swing is less than this of the largest of its
# event is not stored; and a part of the circuit is wide enough when
# widening it moves no stored output by as much as this of that largest
PART_EDGE = 1e-3

# Maximum number of (local strip circuit, active source) responses per write.
PART_RESPONSES = 64


def _in_order(events, calculate):
    """Overlap independent ngspice processes and noise FFTs, retaining at
    most one event per worker. Only the caller writes the waveforms."""
    cpus = process.available_cpus()
    inherited = os.environ.get(process.LOCAL_WORKERS_ENV)
    jobs = process.positive_env_int(inherited, cap=cpus) or 1
    # Each 256-fold noise record can take close to 1 GiB for a 95 ns window at 5 ps.
    workers = min(len(events), cpus // jobs, 4)
    if workers <= 1:
        yield from map(calculate, events)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending: deque[Future[EventWaveforms]] = deque()
        for event in events:
            pending.append(pool.submit(calculate, event))
            if len(pending) == workers:
                yield pending.popleft().result()
        for future in pending:
            yield future.result()


def _solve(chain, currents, event, circuit, cable=None):
    """The voltages of the outputs of a circuit for an event, by the names
    of the outputs; the electrodes of the circuit are some of the currents.
    The cable is that of spice.solve."""
    row_of = {name: k for k, name in enumerate(currents.electrodes)}
    electrodes = list(circuit.sources)
    solved = solve(
        chain,
        electrodes,
        currents.dt,
        event.current[[row_of[name] for name in electrodes]],
        circuit,
        cable,
        compress_zeros=True,
    )
    return dict(zip(circuit.outputs, solved, strict=True))


def _solve_part_with_circuit(chain, currents, event, part_of, hit, cable=None):
    """The voltages of the outputs of the part of the circuit around the
    electrodes `hit` that is wide enough, by their names, together with the
    widened circuit part that produced them: the part with a margin of one is
    widened, its margin doubled each time, until widening it moves no output
    that is stored by PART_EDGE of the largest one, a new one counting as moved
    from zero, or it grows no more."""
    margin = 1
    part = part_of(hit, margin)
    before = _solve(subset_chain(chain, part.outputs), currents, event, part, cable)
    while True:
        margin *= 2
        wider = part_of(hit, margin)
        if list(wider.outputs) == list(part.outputs):
            return before, part
        after = _solve(
            subset_chain(chain, wider.outputs), currents, event, wider, cable
        )
        if _converged(before, after):
            return after, wider
        part, before = wider, after


def _solve_part(chain, currents, event, part_of, hit, cable=None):
    """The voltages of the outputs of the widened circuit part around `hit`."""
    return _solve_part_with_circuit(chain, currents, event, part_of, hit, cable)[0]


def _converged(before, after):
    """Whether widening the strip circuit moved no stored output appreciably."""
    swing = {name: np.abs(voltage).max() for name, voltage in after.items()}
    largest = max(swing.values())
    moved = max(
        np.abs(voltage - before.get(name, 0.0)).max()
        for name, voltage in after.items()
        if swing[name] >= PART_EDGE * largest
    )
    return moved < PART_EDGE * largest


def _hit(electrodes, event):
    return [
        name
        for name, current in zip(electrodes, event.current, strict=True)
        if np.any(current)
    ]


def _small_signals(chain, currents, circuit, cable, part_of, before, longest, count):
    """Yield batches of (event, voltages) in input order. Cache probes for
    the full circuit or the most recently used local circuit and source pairs."""
    dt = currents.dt
    # The response covers the common record after its zero-current pre-window.
    bins = count - before
    has_inline = bool(inline_cables(chain))
    # Lossy inline cables have a short non-causal fractional-delay/dielectric
    # precursor; place the probe impulse after a lead buffer so negative lags
    # are captured cleanly in the convolution kernel without truncating them.
    lead = 256 if has_inline else 1
    nfft = 1 << (longest + bins + (lead if has_inline else 0) - 1).bit_length()
    probe_a = PROBE_CHARGE_C / dt
    row_of = {name: k for k, name in enumerate(currents.electrodes)}
    responses: OrderedDict[tuple, tuple] = OrderedDict()

    def convolve(part, events, key):
        # Sum the sources in frequency space, then restore the DC level once.
        spectrum = np.zeros(
            (len(events), len(part.outputs), nfft // 2 + 1), dtype=complex
        )
        for k, name in enumerate(part.sources):
            traces = [event.current[row_of[name]] for event in events]
            if not any(trace.any() for trace in traces):
                continue
            source = (key, name) if part_of is not None else (name,)
            if source not in responses:
                if part_of is not None and len(responses) == PART_RESPONSES:
                    responses.popitem(last=False)
                probe = np.zeros((len(part.sources), bins + lead))
                probe[k, lead] = probe_a
                sub_chain = subset_chain(chain, part.outputs)
                voltage = solve(
                    sub_chain,
                    list(part.sources),
                    dt,
                    probe,
                    part,
                    cable,
                    compress_zeros=True,
                )
                if has_inline:
                    rest = dc_outputs(sub_chain, list(part.sources), part, cable)[
                        :, None
                    ]
                    kernel = np.zeros((len(part.outputs), nfft), dtype=np.float64)
                    kernel[:, :bins] = (voltage[:, lead:] - rest) / probe_a
                    kernel[:, -lead:] = (voltage[:, :lead] - rest) / probe_a
                    transfer = np.fft.rfft(kernel, nfft)
                else:
                    rest = voltage[:, :1]
                    response = (voltage[:, 1:] - rest) / probe_a
                    transfer = np.fft.rfft(response, nfft)
                responses[source] = rest.copy(), transfer
            elif part_of is not None:
                responses.move_to_end(source)
            rest, transfer = responses[source]
            inputs = np.zeros((len(events), longest))
            for row, trace in zip(inputs, traces, strict=True):
                row[: len(trace)] = trace
            spectrum += np.fft.rfft(inputs, nfft)[:, None, :] * transfer
        # A zero-current pre-window is at rest (plus any tiny inline-cable
        # precursor immediately before the current window).
        voltage = np.empty((len(events), len(part.outputs), count))
        voltage[:, :, :before] = rest
        conv = np.fft.irfft(spectrum, nfft)
        if has_inline and before > 0:
            keep = min(before, lead)
            voltage[:, :, before - keep : before] = conv[:, :, nfft - keep :] + rest
        voltage[:, :, before:] = conv[:, :, :bins] + rest
        return voltage

    # Bound the spectrum to 32 MiB per batch where one event fits.
    spectrum_bytes = (
        (nfft // 2 + 1) * np.dtype(complex).itemsize * max(1, len(circuit.outputs))
    )
    batch_size = max(1, min(32, (32 * 1024**2) // spectrum_bytes))
    for start in range(0, len(currents.events), batch_size):
        batch = currents.events[start : start + batch_size]
        solved: list[dict] = [{} for _ in batch]
        pending = {
            i: hit
            for i, event in enumerate(batch)
            if (hit := _hit(currents.electrodes, event))
        }
        margin = 1
        while pending:
            groups: dict[tuple, tuple] = {}
            for i, hit in pending.items():
                part = circuit if part_of is None else part_of(hit, margin)
                if missing := set(hit).difference(part.sources):
                    raise ValueError(f"No readout current source for {sorted(missing)}")
                if list(part.outputs) == list(solved[i]):
                    continue
                key = (
                    part.lines,
                    tuple(part.sources.items()),
                    tuple(part.outputs.items()),
                )
                groups.setdefault(key, (part, []))[1].append(i)
            wider = {}
            for key, (part, indices) in groups.items():
                events = [batch[i] for i in indices]
                voltages = convolve(part, events, key)
                for i, voltage in zip(indices, voltages, strict=True):
                    result = dict(zip(part.outputs, voltage, strict=True))
                    if part_of is not None and (
                        not solved[i] or not _converged(solved[i], result)
                    ):
                        wider[i] = pending[i]
                    solved[i] = result
            pending = wider
            margin *= 2
        yield list(zip(batch, solved, strict=True))


def _analysed(circuit):
    """For every output of the circuit the output that stands for it: the
    middle one of its group of circuit.alike, or itself."""
    taken = {output: output for output in circuit.outputs}
    for group in circuit.alike:
        for output in group:
            taken[output] = group[len(group) // 2]
    return taken


def noise_spectra(chain, circuit, lowest_hz, highest_hz):
    """Noise spectrum of every output of the circuit, as
    spice.output_noise_spectrum gives it, shape (outputs, frequencies) in
    the order of circuit.outputs, with the frequencies: the outputs of one
    group of circuit.alike take the spectrum of the middle one of the
    group, the others their own. Inline cables can break this symmetry,
    so each output gets its own spectrum then. Each analysis uses the whole circuit."""
    outputs = list(circuit.outputs)
    taken = (
        {output: output for output in outputs}
        if inline_cables(chain)
        else _analysed(circuit)
    )
    analysed = list(dict.fromkeys(taken[output] for output in outputs))
    frequencies, densities = output_noise_spectrum(
        chain, circuit, lowest_hz, highest_hz, analysed
    )
    return frequencies, np.array(
        [densities[analysed.index(taken[output])] for output in outputs]
    )


def _enc(charge_c, noise_v, peak_v):
    """Equivalent noise charge [electrons]; NaN where the charge moves nothing."""
    return charge_c * noise_v / peak_v / ELEMENTARY_CHARGE_C if peak_v > 0 else math.nan


def _injected(chain, currents, circuit, part_of, cable, name, before, count):
    """The rest [V] of an output and its largest deviation from it [V] for
    PROBE_CHARGE_C put on its electrode within one bin, on the record of the
    events: where their currents begin, and as long."""
    if count <= before:
        return math.nan, 0.0
    start = max(before, 1)
    current = np.zeros((len(currents.electrodes), count))
    # A one-bin event still needs the resting voltage for its own ENC.
    if start < count:
        current[currents.electrodes.index(name), start] = PROBE_CHARGE_C / currents.dt
    event = EventCurrents(0, 0.0, current, np.zeros(len(current)), 0.0)
    if part_of is None:
        voltage = _solve(chain, currents, event, circuit, cable)[name]
        rest = (
            float(
                dc_outputs(chain, list(circuit.sources), circuit, cable)[
                    list(circuit.outputs).index(name)
                ]
            )
            if inline_cables(chain)
            else voltage[0]
        )
    else:
        solved_part, part = _solve_part_with_circuit(
            chain, currents, event, part_of, [name], cable
        )
        voltage = solved_part[name]
        if inline_cables(chain):
            sub_chain = subset_chain(chain, part.outputs)
            rest = float(
                dc_outputs(sub_chain, list(part.sources), part, cable)[
                    list(part.outputs).index(name)
                ]
            )
        else:
            rest = voltage[0]
    if cable is not None:
        voltage = through_cable(
            cable.component, cable.length_m[name], voltage, currents.dt
        )
    return rest, np.abs(voltage - rest).max()


def write_waveforms(
    currents_path,
    waveforms_path,
    chain,
    circuit,
    noise_seed,
    cable,
    circuit_values=None,
    pulse_edge=None,
    part_of=None,
    *,
    pre_window_s,
    post_window_s,
    small_signal=False,
    min_duration_s=0.0,
    strict_min_duration=False,
):
    """Solve the chain for every event of the currents file and write the
    output voltages to the waveforms file, event by event.

    chain and circuit are those of spice.solve; the electrodes of the
    currents, the bin width and the time bins of each event are those of the
    currents file, the waveforms are those of the outputs of the circuit. A
    waveforms file an earlier start of the job left is replaced. The file is
    written, with its outputs and, with noise, its spectra, also when the
    currents file holds no event: the digitizer draws the noise of the events
    this position missed from them.

    noise_seed : None for waveforms without noise. Otherwise the seed of the
        noise of the circuit, which ngspice calculates once for the chain
        with the device and the load: every output stored of every event
        gets its own noise, drawn from the seed, the number of the event and
        the place of the output among all outputs alone, whatever else is
        stored. The noise of two outputs has nothing in common. Spectra are
        as noise_spectra gives them; the file keeps them, cable included, as
        write_noise_spectra says.
    cable : None for a read-out without cable. Otherwise the cable.Cable
        behind the outputs, with a length for each output of the circuit. The
        job allows for the greatest delay of all outputs, so that the pulse
        the longest cable delays is whole. Each stored output has cable losses applied
        (cable.through_cable) and its noise spectrum is that of the circuit
        times the modulus of the transfer factor of its cable.
    pre_window_s, post_window_s : finite nonnegative lengths [s] added
        before and after the window of the currents of each event, their
        currents zero: n_pre = ceil(pre_window_s / dt) bins in front, which
        t0 of the file moves back by, and n_post = ceil(post_window_s / dt)
        bins behind. Round the longest such window including cable delay up
        to a standard duration. Pad each event with zero current at the end
        and solve the circuit and draw noise over that common window.
    circuit_values : None, or the values the circuit is made of and where each
        is from, as device_circuit gives them: they are written to the file.
    pulse_edge : None, or the way the pulse of each output goes, as
        pulse_edge.pulse_edges gives it: it is written to the file.
    part_of : None to solve the whole circuit for every event. Otherwise a
        function that gives, for the names of the electrodes with a current
        in an event and a margin, the part of the circuit around
        them that is solved: a circuit of some of the electrodes and
        outputs, by the same names, wider with a wider margin. The part
        is widened as _solve_part says.
    small_signal : use batched convolution around the DC operating point
        instead of event transients. An approximation for nonlinear circuits.

    Of each event only the outputs whose largest swing is at least
    PART_EDGE of the largest of the event are stored, each with its noise:
    those the event hit, its charge or the crosstalk of it. An event without
    current stores none, and no noise.

    With noise, and where every output has the name of an electrode of the
    currents, the file has the equivalent noise charge too, as
    waveforms.read_enc gives it.
    """
    if cable is not None and inline_cables(chain):
        raise ValueError(
            "Cannot combine terminal readout.cable with inline cable stages in readout.amplifier"
        )
    if not isinstance(small_signal, bool):
        raise ValueError("readout.small_signal must be a boolean")
    for name, duration in (
        ("pre_window_s", pre_window_s),
        ("post_window_s", post_window_s),
        ("min_duration_s", min_duration_s),
    ):
        if not math.isfinite(duration) or duration < 0:
            raise ValueError(f"{name} must be finite and nonnegative, got {duration} s")
    outputs = list(circuit.outputs)
    if cable is not None:
        unknown = [name for name in outputs if name not in cable.length_m]
        if unknown:
            raise ValueError(f"The cable has no length for the outputs {unknown}")
    inline_delay_s = max_inline_delay_s(chain, outputs)
    currents = read_currents(currents_path)
    if noise_seed is not None:
        frequencies, densities = noise_spectra(
            chain, circuit, LOWEST_NOISE_HZ, 0.5 / currents.dt
        )
    place = {name: k for k, name in enumerate(outputs)}
    before = math.ceil(round(pre_window_s / currents.dt, 9))
    after = math.ceil(round(post_window_s / currents.dt, 9))

    longest = max((event.current.shape[1] for event in currents.events), default=0)
    delay = (
        inline_delay_s
        if cable is None
        else max((cable.delay_s(name) for name in outputs), default=0.0)
    )
    delay_bins = math.ceil(round(delay / currents.dt, 9))
    base_needed = before + after + delay_bins
    needed = base_needed + longest
    needed_s = needed * currents.dt
    target_s = max(needed_s, min_duration_s)
    duration = ceil_step(target_s) if target_s > 0 else 0.0
    count = max(needed, round(duration / currents.dt))
    if strict_min_duration and min_duration_s > 0 and currents.events:
        expected_duration = ceil_step(max(base_needed * currents.dt, min_duration_s))
        expected_count = max(base_needed, round(expected_duration / currents.dt))
        if count > expected_count:
            raise ValueError(
                f"{waveforms_path}: current drift requires {needed} bins "
                f"({needed_s * 1e9:.6g} ns), exceeding the pre-screened window of "
                f"{expected_count} bins ({expected_duration * 1e9:.6g} ns)"
            )

    if noise_seed is not None:
        # the spectrum of every output as its noise is drawn, cable included:
        # the digitizer draws the windows of the events this place missed from it
        spectra = np.array(
            [
                densities[place[name]]
                * (1.0 if cable is None else np.abs(cable.transfer(name, frequencies)))
                for name in outputs
            ]
        )

        # Equal spectra (including cable loss) share one immutable noise plan,
        # built at most once per distinct spectrum without retaining the large
        # extended bin-power array or serializing distinct spectra across threads.
        plans: dict[bytes, NoisePlan] = {}
        key_locks: dict[bytes, Lock] = {}
        lock = Lock()

        def noise_plan(density):
            key = density.tobytes()
            plan = plans.get(key)
            if plan is not None:
                return plan
            with lock:
                key_lock = key_locks.setdefault(key, Lock())
            with key_lock:
                if key not in plans:
                    grid, psd = power_spectrum(frequencies, density)
                    in_band = band_power(grid, psd, fft_bin_edges(count, currents.dt))
                    plans[key] = prepare_noise_plan(in_band, count)
                return plans[key]

    # an output that is not that of one electrode has no charge of its own
    with_enc = noise_seed is not None and set(outputs) <= set(currents.electrodes)
    if with_enc:
        noise_v = {
            name: total_noise(frequencies, spectra[place[name]]) for name in outputs
        }
        # an output has the answer of the one its noise is taken from, unless
        # terminal cables differ or non-uniform inline cables break symmetry
        inline = inline_cables(chain)
        uniform_inline = all(
            len(set(stage.length_m.values())) <= 1 for _, stage in inline
        )
        stands = {
            name: other
            if uniform_inline
            and (cable is None or cable.length_m[other] == cable.length_m[name])
            else name
            for name, other in _analysed(circuit).items()
        }
        answers = {
            name: _injected(
                chain, currents, circuit, part_of, cable, name, before, count
            )
            for name in dict.fromkeys(stands.values())
        }
        injected = {name: answers[stands[name]] for name in outputs}
        enc_injection = [
            _enc(PROBE_CHARGE_C, noise_v[name], injected[name][1]) for name in outputs
        ]

    def event_enc(event, names, voltage):
        """The ENC [electrons] of the electrode with the most net charge, for
        the currents of the event, and its place among the outputs; NaN and
        -1 without net charge or when that electrode has no stored output."""
        charges = np.abs(event.current.sum(axis=1)) * currents.dt
        name = currents.electrodes[int(charges.argmax())]
        if name not in names or charges.max() == 0:
            return math.nan, -1
        peak = np.abs(voltage[names.index(name)] - injected[name][0]).max()
        return _enc(charges.max(), noise_v[name], peak), place[name]

    def calculate(event):
        bins = event.current.shape[1]
        hit = _hit(currents.electrodes, event)
        if not hit:
            solved = {}
        else:
            longer = dataclasses.replace(
                event,
                current=np.pad(
                    event.current, ((0, 0), (before, count - before - bins))
                ),
            )
            if part_of is None:
                solved = _solve(chain, currents, longer, circuit, cable)
            else:
                solved = _solve_part(chain, currents, longer, part_of, hit, cable)
        return waveform(event, solved)

    def waveform(event, solved):
        swing = {name: np.abs(voltage).max() for name, voltage in solved.items()}
        largest = max(swing.values(), default=0.0)
        names = [
            name
            for name in outputs
            if name in solved and largest > 0 and swing[name] >= PART_EDGE * largest
        ]
        voltage = np.array([solved[name] for name in names]).reshape(len(names), count)
        if cable is not None:
            voltage = np.array(
                [
                    through_cable(
                        cable.component, cable.length_m[name], trace, currents.dt
                    )
                    for name, trace in zip(names, voltage)
                ]
            ).reshape(len(names), count)
        enc = event_enc(event, names, voltage) if with_enc else None
        if noise_seed is not None and names:
            voltage = voltage + np.array(
                [
                    noise_from_bin_power(
                        noise_plan(spectra[place[name]]),
                        count,
                        np.random.default_rng([noise_seed, event.event, place[name]]),
                    )
                    for name in names
                ]
            )
        record = EventWaveforms(
            event.event, event.t0 - before * currents.dt, voltage, names
        )
        return record, enc

    def records():
        if not small_signal:
            yield from _in_order(currents.events, calculate)
            return
        # Probe and convolve on the main thread. Each worker receives the
        # voltage of its own event, even when it finishes out of order.
        for batch in _small_signals(
            chain, currents, circuit, cable, part_of, before, longest, count
        ):
            yield from _in_order(batch, lambda pair: waveform(*pair))

    # Keep the output locked throughout the job, including while ngspice starts.
    pre_window = before * currents.dt
    with h5py.File(str(waveforms_path), "w", track_order=True) as file:
        _create_waveforms_in_file(
            file, outputs, currents.dt, pre_window, circuit_values, pulse_edge
        )
        encs = []
        for record, enc in records():
            encs.append(enc)
            traces = _validated_traces(outputs, record, pulse_edge)
            _append_waveforms_to_file(
                file, outputs, currents.dt, pre_window, record, traces
            )
        if noise_seed is not None:
            _write_noise_spectra_to_file(file, frequencies, spectra)
        if with_enc:
            _write_enc_to_file(file, encs, enc_injection)
