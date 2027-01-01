"""Solve the device, amplifier stages and load together, using ngspice for models."""

import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from raser.core.field.device_circuit import CIRCUIT_TEMPERATURE_C
from raser.supports.dependency import MissingDependency

from . import linear_mna
from .cable import Cable
from .circuit import subcircuit


def _bin_centres(dt, bins):
    """Centres of the bins [s], counted from the start of the run, which is
    one bin before the first bin."""
    return (np.arange(bins) + 1.5) * dt


def _sources(electrodes, dt, currents, circuit):
    if not np.isfinite(dt) or not dt > 0:
        raise ValueError(f"The bin width must be positive, not {dt} s")
    if currents.ndim != 2 or not np.isfinite(currents).all():
        raise ValueError("The currents must be finite rows of time bins")
    if currents.shape[1] == 0:
        raise ValueError("The currents have no time bin")
    if len(electrodes) != len(currents):
        raise ValueError(f"{len(currents)} currents for {len(electrodes)} electrodes")
    if sorted(electrodes) != sorted(circuit.sources):
        raise ValueError(
            f"The currents are of the electrodes {list(electrodes)}; the device "
            f"has current sources for {list(circuit.sources)}"
        )
    return [circuit.sources[name] for name in electrodes]


def _current_sources(electrodes, dt, currents, circuit, *, compress_zeros=False):
    """Lines of the induced current sources, starting one bin at rest."""
    pairs = _sources(electrodes, dt, currents, circuit)
    since_start = _bin_centres(dt, currents.shape[1])
    lines = []
    for k, ((source_from, source_to), current) in enumerate(
        zip(pairs, currents), start=1
    ):
        if not current.any():
            lines.append(f"I{k} {source_from} {source_to} DC 0")
            continue
        times = since_start
        if compress_zeros:
            # Keep both ends of each ramp into or out of a zero stretch.
            nz = current != 0
            keep = nz.copy()
            keep[1:] |= nz[:-1]
            keep[:-1] |= nz[1:]
            times, current = times[keep], current[keep]
        # the bin added in front carries no current: ngspice takes the first
        # value of a source as a current that has been flowing forever
        points = f"{dt / 2:.9g} 0 " + " ".join(
            f"{t:.9g} {i:.9g}" for t, i in zip(times, current)
        )
        lines.append(f"I{k} {source_from} {source_to} PWL({points})")
    return lines


def _transient(dt, bins, raw, vectors):
    """Control lines of the run: one bin more than the currents have. Only
    the vectors written are kept: ngspice keeps every node of every step
    otherwise, which a row of some hundred strips does not fit in.

    The integration is Gear's: with the trapezoidal default, ngspice 41
    does not return when the depletion capacitances meet at a shared node
    that goes to ground through a resistor, its step collapsing.

    The longest step is a quarter of a bin. At each retained corner of
    the current sources, ngspice starts again at a low order, and the
    error of the solve falls on those corners; with steps of a whole bin, its
    own default, a pole of 10 ns on bins of 100 ps is 4e-4 of its peak off
    the exact solution, with a quarter 5e-5.

    wrdata writes the time before each vector, and no names: the two
    variables that change its table, which a .spiceinit may set, are unset."""
    return [
        ".options method=gear",
        f".save {' '.join(vectors)}",
        ".control",
        f"tran {dt:.9g} {dt * (bins + 1):.9g} 0 {dt / 4:.9g}",
        "unset wr_singlescale wr_vecnames",
        f"wrdata {raw} {' '.join(vectors)}",
        ".endc",
        ".end",
    ]


def _ngspice():
    """The ngspice program, or what is missing and how to get it."""
    program = shutil.which("ngspice")
    if program is None:
        raise MissingDependency(
            "ngspice is not installed",
            "Install it with conda install -c conda-forge ngspice on x86 Linux, "
            "or with env/install-ngspice.sh on macOS arm64 and Linux aarch64",
        )
    return program


def _run(netlist_text, raw, dt, bins, vectors):
    """Run ngspice on the netlist and return the `vectors` vectors it wrote
    to raw on the bins of the induced currents, shape (vectors, bins). What
    it wrote has to be numbers, a time and a value for each vector, along one
    time axis that goes on to the last bin, or RuntimeError is raised:
    between its points the vectors are taken as straight lines, which says
    nothing of a run that stopped early."""
    netlist = Path(raw).with_name("run.cir")
    netlist.write_text(netlist_text, encoding="utf-8")
    subprocess.run(
        [_ngspice(), "-b", str(netlist)],
        check=True,
        capture_output=True,
        text=True,
    )
    data = np.loadtxt(raw, dtype=np.float64, ndmin=2)
    if not data.size or not np.isfinite(data).all():
        raise RuntimeError(
            f"ngspice wrote no values, or values that are not finite, to {raw}"
        )
    # wrdata writes a time column before each vector
    if data.shape[1] != 2 * vectors:
        raise RuntimeError(
            f"ngspice wrote {data.shape[1]} columns to {raw}: {vectors} vectors, "
            f"each after its time, are {2 * vectors}"
        )
    solved_times = data[:, 0]
    since_start = _bin_centres(dt, bins)
    if (data[:, ::2] != solved_times[:, np.newaxis]).any() or (
        np.diff(solved_times) < 0
    ).any():
        raise RuntimeError(
            f"The time columns ngspice wrote to {raw} differ, or go back"
        )
    if not solved_times[0] <= since_start[0] <= since_start[-1] <= solved_times[-1]:
        raise RuntimeError(
            f"The transient ngspice wrote to {raw} is from {solved_times[0]:.9g} s "
            f"to {solved_times[-1]:.9g} s: the bins are from {since_start[0]:.9g} s "
            f"to {since_start[-1]:.9g} s"
        )
    return np.array(
        [
            np.interp(since_start, solved_times, data[:, column])
            for column in range(1, data.shape[1], 2)
        ]
    )


def _chain(chain, circuit, cable=None, *, line_losses=None):
    """Lines of the stages and the load behind each output of the device, with
    the device itself, and the node of the load of each output, in the order
    of circuit.outputs. With a cable (cable.Cable), a lossless line of its
    impedance and of the delay of the output lies between the last stage and
    the load of each output whose cable is longer than zero."""
    stages = chain["stages"]
    if "load" in stages:
        raise ValueError('A stage cannot be named "load"')
    lines = [" > ".join(["device", *stages, "load"])]
    models: list[list[str]] = []
    for part in (*stages.values(), chain["load"]):
        if isinstance(part, Cable):
            if line_losses is None or cable is not None or part is chain["load"]:
                raise ValueError(
                    "An inline cable requires a noise analysis and a separate load"
                )
            if set(part.length_m) != set(circuit.outputs):
                raise ValueError(
                    "Inline cable lengths must cover exactly the circuit outputs"
                )
            continue
        if "models" in part and part["models"] not in models:
            models.append(part["models"])
    for block in models:
        lines.extend(block)
    lines.extend(
        subcircuit(name, stage).rstrip()
        for name, stage in stages.items()
        if not isinstance(stage, Cable)
    )
    lines.append(subcircuit("load", chain["load"]).rstrip())
    outputs = []
    for k, (read_out, output) in enumerate(circuit.outputs.items(), start=1):
        # the output of a stage is the input of the next one; without a
        # stage the load is on the device itself
        nodes = [output]
        if stages:
            nodes.extend(f"in{k}_{j}" for j in range(2, len(stages) + 1))
            nodes.append(f"out{k}")
        for j, (name, stage) in enumerate(stages.items()):
            if isinstance(stage, Cable):
                z, flight, skin, dielectric = stage.line_parameters(read_out)
                if flight == 0:
                    nodes[j + 1] = nodes[j]
                    continue
                tag = f"t{k}_{j + 1}"
                lines.append(
                    f"{tag} {nodes[j]} 0 {nodes[j + 1]} 0 Z0={z:.17g} TD={flight:.17g}"
                )
                if skin or dielectric:
                    line_losses[tag] = (skin, dielectric)
            else:
                lines.append(f"X{k}_{j + 1} {nodes[j]} {nodes[j + 1]} {name}")
        if cable is not None and cable.length_m[read_out] > 0:
            lines.append(
                f"T{k} {nodes[-1]} 0 cable{k} 0 "
                f"Z0={cable.impedance_ohm:.9g} TD={cable.delay_s(read_out):.9g}"
            )
            nodes.append(f"cable{k}")
        lines.append(f"Xload{k} {nodes[-1]} load")
        outputs.append(nodes[-1])
    lines.extend(circuit.lines)
    return lines, outputs


def write_netlist(
    chain, electrodes, dt, currents, circuit, raw, cable=None, *, compress_zeros=False
):
    """Netlist of one transient run.

    The device, the amplifier stages and the load follow one another.
    chain["stages"] holds the stages under their names, from the device to the
    load, and chain["load"] the load, each as circuit.subcircuit describes
    them: a stage with the ports "in" and "out", the load with the port "in".
    Every output of the device gets its own copy of each stage and of the
    load. The models a stage or the load brings stand once in the netlist.
    The first stage of the k-th output (from 1) reads its node;
    ``out<k>`` is the output of its last stage and the input of its load. A
    chain without stages has the load on the output node of the device.
    Ground is node 0.

    electrodes : names of the electrodes the currents are induced on, in the
        order of the rows of currents. They have to be those the circuit has
        current sources for; its outputs may be others.
    dt : width of a time bin of the induced currents [s].
    currents : induced currents [A], shape (electrodes, bins), each value the
        mean current in its bin. A positive current flows through the source
        from the first to the second node the circuit gives for the electrode.
    circuit : DeviceCircuit.
    raw : file ngspice writes the voltages on the loads to.
    cable : None, or the cable.Cable behind the outputs: each output with a
        cable longer than zero has a lossless transmission line, the T
        element of its impedance and delay, between its last stage and its
        load. The losses of the cable are not in the netlist.
    compress_zeros : omit redundant zeros in events and convolution probes.
        Settling probes keep every bin centre as ngspice restarts at PWL points,
        which can change the last bin above the settling threshold.

    The run starts one bin before the first bin, with the circuit at rest and
    no current in that bin, and lasts to the end of the last bin, with the
    bin width as step.
    """
    currents = np.atleast_2d(np.asarray(currents, dtype=np.float64))
    sources = _current_sources(
        electrodes, dt, currents, circuit, compress_zeros=compress_zeros
    )

    lines, outputs = _chain(chain, circuit, cable)
    return _transient_netlist(lines, outputs, sources, dt, currents.shape[1], raw)


def _transient_netlist(lines, outputs, sources, dt, bins, raw):
    lines.extend(sources)
    lines.extend(_transient(dt, bins, raw, [f"v({node})" for node in outputs]))
    return "\n".join(lines) + "\n"


def solve(
    chain, electrodes, dt, currents, circuit, cable=None, *, compress_zeros=False
):
    """Output voltages [V] on the bins of the induced currents, shape
    (outputs, bins), in the order of circuit.outputs, on the load of each
    output. The arguments are those of write_netlist."""
    currents = np.atleast_2d(np.asarray(currents, dtype=np.float64))
    lines, outputs = _chain(chain, circuit, cable)
    linear = linear_mna.assemble(lines[1:], outputs)
    if linear is not None:
        pairs = _sources(electrodes, dt, currents, circuit)
        voltage = linear.transient(pairs, dt, currents)
        if voltage is not None:
            return voltage
    with tempfile.TemporaryDirectory() as folder:
        raw = Path(folder) / "out.raw"
        sources = _current_sources(
            electrodes, dt, currents, circuit, compress_zeros=compress_zeros
        )
        netlist = _transient_netlist(
            lines, outputs, sources, dt, currents.shape[1], raw
        )
        return _run(netlist, raw, dt, currents.shape[1], len(circuit.outputs))


def write_short_circuit_netlist(electrodes, dt, currents, circuit, raw):
    """Netlist of one transient run of the device alone, with each of its
    outputs shorted to ground. electrodes, dt, currents and circuit are those of
    write_netlist; raw is the file ngspice writes the currents in the shorts
    to, in the order of circuit.outputs."""
    currents = np.atleast_2d(np.asarray(currents, dtype=np.float64))
    sources = _current_sources(electrodes, dt, currents, circuit)
    lines = ["device > short", *sources]
    shorts = []
    for k, output in enumerate(circuit.outputs.values(), start=1):
        lines.append(f"Vshort{k} {output} 0 0")
        shorts.append(f"i(Vshort{k})")
    lines.extend(circuit.lines)
    lines.extend(_transient(dt, currents.shape[1], raw, shorts))
    return "\n".join(lines) + "\n"


def short_circuit_currents(electrodes, dt, currents, circuit):
    """Currents [A] the device drives into a short at each of its outputs, on
    the bins of the induced currents, shape (outputs, bins), in the order of
    circuit.outputs. A positive current flows from the output node into the
    short."""
    currents = np.atleast_2d(np.asarray(currents, dtype=np.float64))
    linear = linear_mna.assemble(circuit.lines, circuit.outputs.values(), ports=True)
    if linear is not None:
        pairs = _sources(electrodes, dt, currents, circuit)
        shorts = linear.transient(pairs, dt, currents)
        if shorts is not None:
            return shorts
    with tempfile.TemporaryDirectory() as folder:
        raw = Path(folder) / "out.raw"
        netlist = write_short_circuit_netlist(electrodes, dt, currents, circuit, raw)
        return _run(netlist, raw, dt, currents.shape[1], len(circuit.outputs))


# frequencies per decade the output noise is calculated at
PER_DECADE = 50


def write_noise_netlist(chain, circuit, lowest_hz, highest_hz, raws):
    """Netlist of the noise analysis of some outputs. chain and circuit are
    those of write_netlist; raws are the files ngspice writes the spectra to,
    by the names of the outputs analysed."""
    losses: dict[str, tuple[float, float]] = {}
    lines, nodes = _chain(chain, circuit, line_losses=losses)
    return _noise_netlist(lines, nodes, circuit, lowest_hz, highest_hz, raws, losses)


def _noise_grid(lowest_hz, highest_hz):
    if not 0 < lowest_hz < highest_hz < np.inf:
        raise ValueError("Noise frequencies must be positive and increasing")
    count = int(np.floor(PER_DECADE * np.log10(highest_hz / lowest_hz) + 1e-10)) + 1
    return lowest_hz * 10 ** (np.arange(count) / PER_DECADE)


def _noise_line(line, losses, highest_hz):
    """Matched T attenuator at one frequency, transparent at DC.

    The parallel LC shorts each arm at DC and opens at resonance. The
    series LC opens the shunt at DC and shorts at resonance. At the
    analysis frequency only the three noisy resistors and phase remain.
    """
    tag, a, _, b, _, z0, delay = line.split()
    z = float(z0.split("=")[1])
    td = float(delay.split("=")[1])
    skin, dielectric = losses[tag]
    # Matched pads cascade without reflections. Keep each shunt resolvable
    # even when transmission through the complete line is very small.
    peak = skin * np.sqrt(highest_hz) + dielectric * highest_hz
    if np.exp(-peak) == 0:
        raise ValueError(f"Cable transmission underflows for {tag} at {highest_hz} Hz")
    count = max(1, int(np.ceil(peak / -np.log(np.sqrt(np.finfo(float).eps)))))
    loss = f"({skin / count:.17g}*sqrt(raser_hz)+{dielectric / count:.17g}*raser_hz)"
    arm = f"{{{z:.17g}*tanh({loss}/2)}}"
    shunt = f"{{{z:.17g}/sinh({loss})}}"
    cap = f"{{{1 / (2 * np.pi * z):.17g}/raser_hz}}"
    ind = f"{{{z / (2 * np.pi):.17g}/raser_hz}}"
    time = f"{{{td:.17g}+{skin / (2 * np.pi):.17g}/sqrt(raser_hz)}}"
    left = f"{tag}a"
    rows = [f"{tag} {a} 0 {left} 0 {z0} TD={time}"]
    for i in range(count):
        pad = f"{tag}p{i}"
        right = b if i == count - 1 else f"{pad}out"
        for suffix, end in (("l", left), ("r", right)):
            for kind, value in (("R", arm), ("L", ind), ("C", cap)):
                rows.append(f"{kind}{pad}{suffix} {end} {pad}b {value}")
        # Isolate the shunt conductance from the DC node with its capacitor.
        rows.extend(
            [
                f"C{pad}s {pad}b {pad}c {cap}",
                f"L{pad}s {pad}c {pad}d {ind}",
                f"R{pad}s {pad}d 0 {shunt}",
            ]
        )
        left = right
    return "\n".join(rows)


def _noise_netlist(lines, nodes, circuit, lowest_hz, highest_hz, raws, losses=None):
    # the dtemp of the resistors of the device counts from it
    lines.append(f".temp {CIRCUIT_TEMPERATURE_C:g}")
    node_of = dict(zip(circuit.outputs, nodes))
    # the analysis asks for a source, which leaves the noise at the output
    # as it is: the place of an induced current
    source_from, source_to = next(iter(circuit.sources.values()))
    lines.append(f"I1 {source_from} {source_to} dc 0 ac 1")
    control = [".control", "unset wr_singlescale wr_vecnames"]
    if losses:
        # Re-evaluate the passive equivalents at each frequency in the
        # same ngspice process. Each reset recomputes the DC operating point.
        frequencies = _noise_grid(lowest_hz, highest_hz)
        lines = [
            _noise_line(line, losses, frequencies[-1])
            if line.partition(" ")[0] in losses
            else line
            for line in lines
        ]
        lines.insert(1, f".param raser_hz={lowest_hz:.17g}")
        control.extend(["unset appendwrite", "set numdgt=16", "set noaskquit"])
        for frequency in frequencies:
            hz = f"{frequency:.17g}"
            control.extend([f"alterparam raser_hz={hz}", "reset"])
            for output, raw in raws.items():
                control.extend(
                    [
                        f"noise v({node_of[output]}) I1 lin 1 {hz} {hz}",
                        "setplot noise1",
                        f"wrdata {raw} onoise_spectrum",
                        "destroy all",
                    ]
                )
            control.append("set appendwrite")
        return "\n".join([*lines, *control, ".endc", ".end", ""])
    for k, (output, raw) in enumerate(raws.items(), 1):
        control.append(
            f"noise v({node_of[output]}) I1 dec {PER_DECADE} "
            f"{lowest_hz:.9g} {highest_hz:.9g}"
        )
        # every analysis leaves two plots: the spectra, then their integrals
        control.append(f"setplot noise{2 * k - 1}")
        control.append(f"wrdata {raw} onoise_spectrum")
    lines.extend([*control, ".endc", ".end"])
    return "\n".join(lines) + "\n"


def output_noise_spectrum(chain, circuit, lowest_hz, highest_hz, outputs=None):
    """Noise of the circuit at outputs, calculated from the
    thermal noise of the resistors and the noise of the device models:
    the frequencies [Hz], from lowest_hz to highest_hz, and
    the amplitude spectral density at them [V / sqrt(Hz)], shape (outputs,
    frequencies). chain and circuit are those of write_netlist; the device and
    the load are part of the circuit.

    outputs : names of the outputs analysed, in the order of the spectra;
        None for all those of the circuit, in their order. The whole circuit
        is in each analysis, and each takes as long as the circuit is large.

    The noise of one output is taken by itself: what several outputs have in
    common is not given.
    """
    losses: dict[str, tuple[float, float]] = {}
    lines, nodes = _chain(chain, circuit, line_losses=losses)
    linear = linear_mna.assemble(lines[1:], nodes, line_losses=losses)
    if linear is not None:
        frequencies = _noise_grid(lowest_hz, highest_hz)
        place = {name: k for k, name in enumerate(circuit.outputs)}
        indices = [place[name] for name in (place if outputs is None else outputs)]
        return frequencies, linear.spectrum(frequencies, indices)
    with tempfile.TemporaryDirectory() as folder:
        raws = {
            output: Path(folder) / f"noise{k}.raw"
            for k, output in enumerate(circuit.outputs if outputs is None else outputs)
        }
        netlist = Path(folder) / "noise.cir"
        netlist.write_text(
            _noise_netlist(lines, nodes, circuit, lowest_hz, highest_hz, raws, losses),
            encoding="utf-8",
        )
        subprocess.run(
            [_ngspice(), "-b", str(netlist)], check=True, capture_output=True, text=True
        )
        spectra = [np.loadtxt(raw, dtype=np.float64, ndmin=2) for raw in raws.values()]
    for raw, spectrum in zip(raws.values(), spectra):
        if (
            not spectrum.size
            or spectrum.shape[1] != 2
            or not np.isfinite(spectrum).all()
            or not np.array_equal(spectrum[:, 0], spectra[0][:, 0])
        ):
            raise RuntimeError(
                f"Invalid ngspice noise table {raw}: expected the same frequencies "
                "and one finite density column per output"
            )
    if losses:
        expected = _noise_grid(lowest_hz, highest_hz)
        if len(spectra[0]) != len(expected) or not np.allclose(
            spectra[0][:, 0], expected, rtol=1e-10, atol=0
        ):
            raise RuntimeError(
                "Incomplete ngspice frequency grid for inline cable noise"
            )
    return spectra[0][:, 0], np.array([spectrum[:, 1] for spectrum in spectra])
