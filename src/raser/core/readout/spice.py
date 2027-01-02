"""Solve the device, amplifier stages and load together, using ngspice for models."""

from dataclasses import dataclass
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from raser.core.field.device_circuit import CIRCUIT_TEMPERATURE_C
from raser.supports.dependency import MissingDependency

from . import linear_mna
from .cable import Cable, inline_cables, propagate_wave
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
            if cable is not None or part is chain["load"]:
                raise ValueError(
                    "An inline cable requires a separate load and cannot be "
                    "combined with a terminal cable"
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
                if (skin or dielectric) and line_losses is None:
                    raise ValueError(
                        "Lossy inline cables cannot be written to a single "
                        "transient netlist; call spice.solve"
                    )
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


@dataclass(frozen=True)
class _LossyCut:
    index: int
    stage_name: str
    a_node: str
    b_node: str
    z0: float
    delay_s: float
    skin: float
    dielectric: float
    left_block: int
    right_block: int


@dataclass
class _BlockSpec:
    block_id: int
    lines: list[str]
    device_sources: bool
    ports: list[tuple[int, str, str, float]]  # (cut_index, side 'a'|'b', node, z0)
    output_targets: list[tuple[int, str]]  # (output_index, node)
    used_stages: set[str]
    uses_load: bool = False


def _header_for(chain, stage_names, *, include_load):
    """Build title, deduplicated external models, and subcircuit definitions
    for the subset of stages (and optionally load) instantiated by a block."""
    stages = chain["stages"]
    selected = [
        (name, stages[name])
        for name in stages
        if name in stage_names and not isinstance(stages[name], Cable)
    ]
    parts = [part for _, part in selected]
    if include_load:
        parts.append(chain["load"])
    models: list[list[str]] = []
    for part in parts:
        if "models" in part and part["models"] not in models:
            models.append(part["models"])
    header: list[str] = [" > ".join(["device", *stages, "load"])]
    for block in models:
        header.extend(block)
    header.extend(subcircuit(name, stage).rstrip() for name, stage in selected)
    if include_load:
        header.append(subcircuit("load", chain["load"]).rstrip())
    return header


def _pwl_voltage_source(name, n_pos, n_neg, dt, values, v_dc, *, compress_zeros=False):
    """PWL voltage source anchored at ``(dt / 2, v_dc)`` matching ``_current_sources``."""
    values = np.asarray(values, dtype=np.float64)
    if not np.any(values != v_dc):
        return f"{name} {n_pos} {n_neg} DC {v_dc:.17g}"
    times = _bin_centres(dt, len(values))
    if compress_zeros:
        nz = values != v_dc
        keep = nz.copy()
        keep[1:] |= nz[:-1]
        keep[:-1] |= nz[1:]
        times, values = times[keep], values[keep]
    points = f"{dt / 2:.9g} {v_dc:.17g} " + " ".join(
        f"{t:.9g} {v:.17g}" for t, v in zip(times, values, strict=True)
    )
    return f"{name} {n_pos} {n_neg} PWL({points})"


def _partition_lossy_inline(chain, circuit):
    """Split a circuit with lossy inline cables into topological blocks joined
    only by lossy cable traveling-wave cuts. Zero-length cables stay shorted
    and lossless inline cables stay as native T lines inside their block."""
    stages = chain["stages"]
    if "load" in stages:
        raise ValueError('A stage cannot be named "load"')
    models: list[list[str]] = []
    for part in (*stages.values(), chain["load"]):
        if isinstance(part, Cable):
            if part is chain["load"]:
                raise ValueError("An inline cable requires a separate load")
            if set(part.length_m) != set(circuit.outputs):
                raise ValueError(
                    "Inline cable lengths must cover exactly the circuit outputs"
                )
            continue
        if "models" in part and part["models"] not in models:
            models.append(part["models"])
    header = _header_for(chain, set(stages), include_load=True)

    blocks: list[_BlockSpec] = [
        _BlockSpec(0, list(circuit.lines), True, [], [], set(), False)
    ]
    cuts: list[_LossyCut] = []

    for out_idx, (read_out, dev_node) in enumerate(circuit.outputs.items()):
        k = out_idx + 1
        nodes = [dev_node]
        if stages:
            nodes.extend(f"in{k}_{j}" for j in range(2, len(stages) + 1))
            nodes.append(f"out{k}")
        cur_block = 0
        for j, (name, stage) in enumerate(stages.items()):
            if isinstance(stage, Cable):
                z, flight, skin, dielectric = stage.line_parameters(read_out)
                if flight == 0:
                    nodes[j + 1] = nodes[j]
                    continue
                if skin or dielectric:
                    new_id = len(blocks)
                    blocks.append(_BlockSpec(new_id, [], False, [], [], set(), False))
                    cut_idx = len(cuts)
                    cuts.append(
                        _LossyCut(
                            index=cut_idx,
                            stage_name=name,
                            a_node=nodes[j],
                            b_node=nodes[j + 1],
                            z0=z,
                            delay_s=flight,
                            skin=skin,
                            dielectric=dielectric,
                            left_block=cur_block,
                            right_block=new_id,
                        )
                    )
                    blocks[cur_block].ports.append((cut_idx, "a", nodes[j], z))
                    blocks[new_id].ports.append((cut_idx, "b", nodes[j + 1], z))
                    cur_block = new_id
                else:
                    tag = f"t{k}_{j + 1}"
                    blocks[cur_block].lines.append(
                        f"{tag} {nodes[j]} 0 {nodes[j + 1]} 0 Z0={z:.17g} TD={flight:.17g}"
                    )
            else:
                blocks[cur_block].used_stages.add(name)
                blocks[cur_block].lines.append(
                    f"X{k}_{j + 1} {nodes[j]} {nodes[j + 1]} {name}"
                )
        blocks[cur_block].uses_load = True
        blocks[cur_block].lines.append(f"Xload{k} {nodes[-1]} load")
        blocks[cur_block].output_targets.append((out_idx, nodes[-1]))
    return header, blocks, cuts


def _dc_operating_point(header, blocks, cuts, output_count):
    """Compute exact DC output voltages and DC traveling waves across every
    lossy inline cable cut by shorting each cut with a 0 V DC source."""
    dc_lines = list(header)
    for block in blocks:
        dc_lines.extend(block.lines)
    for cut in cuts:
        dc_lines.append(f"Vrcab{cut.index} {cut.a_node} {cut.b_node} dc 0")

    output_nodes = [""] * output_count
    for block in blocks:
        for out_idx, node in block.output_targets:
            output_nodes[out_idx] = node
    cut_nodes = [cut.a_node for cut in cuts]
    lin = linear_mna.assemble(dc_lines[1:], [*output_nodes, *cut_nodes])
    if lin is not None:
        sol = lin.dc_solution()
        v_out_dc = np.array(
            [sol[lin.nodes[node.lower()]] for node in output_nodes], dtype=np.float64
        )
        v_cut_dc = np.array(
            [sol[lin.nodes[node.lower()]] for node in cut_nodes], dtype=np.float64
        )
        i_cut_dc = np.array(
            [sol[lin.vsources[f"vrcab{cut.index}"]] for cut in cuts], dtype=np.float64
        )
    else:
        vectors = [
            *(f"v({node})" for node in output_nodes),
            *(f"v({node})" for node in cut_nodes),
            *(f"i(vrcab{cut.index})" for cut in cuts),
        ]
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / "dc.raw"
            deck = "\n".join(
                [
                    *dc_lines,
                    ".control",
                    "unset wr_singlescale wr_vecnames",
                    "set numdgt=16",
                    "set noaskquit",
                    "op",
                    f"wrdata {raw} {' '.join(vectors)}",
                    ".endc",
                    ".end",
                    "",
                ]
            )
            netlist = Path(folder) / "dc.cir"
            netlist.write_text(deck, encoding="utf-8")
            subprocess.run(
                [_ngspice(), "-b", str(netlist)],
                check=True,
                capture_output=True,
                text=True,
            )
            row = np.atleast_1d(np.loadtxt(raw, dtype=np.float64)).reshape(-1)
            if row.size != 2 * len(vectors) or not np.isfinite(row).all():
                raise RuntimeError(
                    "Invalid ngspice DC operating point for inline cables"
                )
            vals = row[1::2]
            n_out = len(output_nodes)
            n_cut = len(cuts)
            v_out_dc = vals[:n_out]
            v_cut_dc = vals[n_out : n_out + n_cut]
            i_cut_dc = vals[n_out + n_cut :]
    # Outgoing DC waves: v_out_a leaves left_block toward right_block,
    # v_out_b leaves right_block toward left_block.
    z0 = np.array([cut.z0 for cut in cuts], dtype=np.float64)
    v_out_a_dc = 0.5 * (v_cut_dc + z0 * i_cut_dc)
    v_out_b_dc = 0.5 * (v_cut_dc - z0 * i_cut_dc)
    return v_out_dc, v_out_a_dc, v_out_b_dc


class _BlockSolver:
    """Transient solver for one connected sub-circuit between lossy cable cuts."""

    def __init__(
        self,
        header,
        spec: _BlockSpec,
        electrodes,
        circuit,
        v_inc_dc: dict[tuple[int, str], float],
        *,
        compress_zeros: bool,
    ):
        self.spec = spec
        self.electrodes = electrodes
        self.circuit = circuit
        self.compress_zeros = compress_zeros
        self.observed: list[str] = list(
            dict.fromkeys(
                [
                    *(node for _, _, node, _ in spec.ports),
                    *(node for _, node in spec.output_targets),
                ]
            )
        )
        self.obs_index = {node: idx for idx, node in enumerate(self.observed)}
        self.v_inc_dc = [v_inc_dc[(c, side)] for c, side, _, _ in spec.ports]

        # Build Norton linear netlist (matched Z0 to ground + DC current offset)
        lin_lines = [*header[1:], *spec.lines]
        self.lin_sources: list[tuple[str, str]] = (
            [circuit.sources[name] for name in electrodes]
            if spec.device_sources
            else []
        )
        for p, (_, _, node, z0) in enumerate(spec.ports):
            lin_lines.append(f"Rrcabp{p} {node} 0 {z0:.17g}")
            idc = 2.0 * self.v_inc_dc[p] / z0
            if idc != 0.0:
                lin_lines.append(f"Ircabdc{p} 0 {node} dc {idc:.17g}")
            self.lin_sources.append(("0", node))
        self.linear = linear_mna.assemble(lin_lines, self.observed)

        # Build Thevenin ngspice netlist (matched Z0 in series with PWL voltage source)
        self.ng_lines = [*header, *spec.lines]
        for p, (_, _, node, z0) in enumerate(spec.ports):
            self.ng_lines.append(f"Rrcabp{p} {node} rcabe{p} {z0:.17g}")

    def solve(self, dt, device_currents, port_v_inc):
        bins = device_currents.shape[1]
        if self.linear is not None:
            rows = list(device_currents) if self.spec.device_sources else []
            for p, (_, _, _, z0) in enumerate(self.spec.ports):
                rows.append(2.0 * (port_v_inc[p] - self.v_inc_dc[p]) / z0)
            currents = (
                np.vstack(rows) if rows else np.zeros((0, bins), dtype=np.float64)
            )
            solved = self.linear.transient(self.lin_sources, dt, currents)
            if solved is not None:
                return solved
        sources = (
            _current_sources(
                self.electrodes,
                dt,
                device_currents,
                self.circuit,
                compress_zeros=self.compress_zeros,
            )
            if self.spec.device_sources
            else []
        )
        for p, v_inc in enumerate(port_v_inc):
            sources.append(
                _pwl_voltage_source(
                    f"Vrcabe{p}",
                    f"rcabe{p}",
                    "0",
                    dt,
                    2.0 * v_inc,
                    2.0 * self.v_inc_dc[p],
                    compress_zeros=self.compress_zeros,
                )
            )
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / "out.raw"
            netlist = _transient_netlist(
                list(self.ng_lines), self.observed, sources, dt, bins, raw
            )
            return _run(netlist, raw, dt, bins, len(self.observed))


def _anderson_mix(
    x_hist: list[np.ndarray],
    r_hist: list[np.ndarray],
    scale_vec: np.ndarray | None = None,
) -> np.ndarray | None:
    """Anderson acceleration step on flat vector history ``(x_k, r_k = F(x_k) - x_k)``."""
    m = len(x_hist) - 1
    if m < 1:
        return None
    dr = np.column_stack([r_hist[k + 1] - r_hist[k] for k in range(m)])
    dx = np.column_stack([x_hist[k + 1] - x_hist[k] for k in range(m)])
    if scale_vec is not None:
        safe_scale = np.where(scale_vec > 0.0, scale_vec, 1.0)
        dr_solve = dr / safe_scale[:, None]
        rhs = r_hist[-1] / safe_scale
    else:
        dr_solve = dr
        rhs = r_hist[-1]
    if not (np.isfinite(dr_solve).all() and np.isfinite(rhs).all()):
        return None
    try:
        gamma, *_ = np.linalg.lstsq(dr_solve, rhs, rcond=1e-10)
    except np.linalg.LinAlgError:
        return None
    if not np.isfinite(gamma).all() or float(np.max(np.abs(gamma))) > 1e6:
        return None
    step = dx + dr
    if not np.isfinite(step).all():
        return None
    x_next = (x_hist[-1] + r_hist[-1]) - step @ gamma
    return x_next if np.isfinite(x_next).all() else None


def _solve_lossy_inline(
    chain, electrodes, dt, currents, circuit, *, compress_zeros=False
):
    """Exact traveling-wave (Bergeron) waveform relaxation for linear and
    nonlinear circuits containing lossy inline cables.

    Every lossy cable cut propagates perturbation waves with the exact same
    frequency-domain factor p(f) = exp(-2j*pi*f*tau - a_s*sqrt(f)*(1+i) - a_d*f)
    used by noise_spectra and through_cable, while preserving exact DC bias and
    full large-signal nonlinearity inside each sub-block.
    """
    _sources(electrodes, dt, currents, circuit)
    bins = currents.shape[1]
    n_out = len(circuit.outputs)
    header, blocks, cuts = _partition_lossy_inline(chain, circuit)
    v_out_dc, v_out_a_dc, v_out_b_dc = _dc_operating_point(header, blocks, cuts, n_out)
    if not currents.any():
        return np.repeat(v_out_dc[:, None], bins, axis=1)

    v_inc_dc: dict[tuple[int, str], float] = {}
    for cut in cuts:
        # Wave entering left_block at 'a' came from right_block ('b' outgoing);
        # wave entering right_block at 'b' came from left_block ('a' outgoing).
        v_inc_dc[(cut.index, "a")] = float(v_out_b_dc[cut.index])
        v_inc_dc[(cut.index, "b")] = float(v_out_a_dc[cut.index])

    solvers = [
        _BlockSolver(
            _header_for(chain, spec.used_stages, include_load=spec.uses_load),
            spec,
            electrodes,
            circuit,
            v_inc_dc,
            compress_zeros=compress_zeros,
        )
        for spec in blocks
    ]
    all_linear = all(solver.linear is not None for solver in solvers)
    max_iters = 128 if all_linear else 64
    tol = 1e-5

    n_cuts = len(cuts)
    x_dc = np.concatenate(
        [np.full(bins, v_out_b_dc[m], dtype=np.float64) for m in range(n_cuts)]
    )
    x = x_dc.copy()
    v_inc_b = [np.full(bins, v_out_a_dc[m], dtype=np.float64) for m in range(n_cuts)]
    cached_inputs: list[tuple[np.ndarray, ...] | None] = [None] * len(blocks)
    cached_results: list[np.ndarray | None] = [None] * len(blocks)
    prev_out: np.ndarray | None = None
    x_hist: list[np.ndarray] = []
    r_hist: list[np.ndarray] = []
    last_rel = math.inf

    for iteration in range(1, max_iters + 1):
        v_inc_a = [x[m * bins : (m + 1) * bins] for m in range(n_cuts)]
        v_out_b_next = [
            np.full(bins, v_out_b_dc[m], dtype=np.float64) for m in range(n_cuts)
        ]
        out = np.empty((n_out, bins), dtype=np.float64)
        emitted_a = np.zeros(n_cuts, dtype=np.float64)
        emitted_b = np.zeros(n_cuts, dtype=np.float64)

        # Gauss-Seidel sweep in topological order from block 0 downstream.
        for b_id, solver in enumerate(solvers):
            port_waves = tuple(
                v_inc_a[c] if side == "a" else v_inc_b[c]
                for c, side, _, _ in solver.spec.ports
            )
            if not solver.spec.device_sources and all(
                np.all(w == w_dc)
                for w, w_dc in zip(port_waves, solver.v_inc_dc, strict=True)
            ):
                # No transient excitation enters this sub-block: keep exact DC
                # so unexcited nonlinear branches do not inject SPICE jitter.
                for c, side, _, _ in solver.spec.ports:
                    if side == "a":
                        v_inc_b[c] = np.full(bins, v_out_a_dc[c], dtype=np.float64)
                    else:
                        v_out_b_next[c] = np.full(bins, v_out_b_dc[c], dtype=np.float64)
                for out_idx, _ in solver.spec.output_targets:
                    out[out_idx] = np.full(bins, v_out_dc[out_idx], dtype=np.float64)
                continue
            prev_in = cached_inputs[b_id]
            prev_res = cached_results[b_id]
            if (
                prev_in is not None
                and prev_res is not None
                and all(
                    np.array_equal(cur_w, old_w)
                    for cur_w, old_w in zip(port_waves, prev_in, strict=True)
                )
            ):
                solved = prev_res
            else:
                solved = solver.solve(dt, currents, port_waves)
                cached_inputs[b_id] = tuple(w.copy() for w in port_waves)
                cached_results[b_id] = solved

            for (c, side, node, _), w_inc in zip(
                solver.spec.ports, port_waves, strict=True
            ):
                v_port = solved[solver.obs_index[node]]
                v_out_wave = v_port - w_inc
                cut = cuts[c]
                if side == "a":
                    pert = v_out_wave - v_out_a_dc[c]
                    emitted_a[c] = max(emitted_a[c], float(np.max(np.abs(pert))))
                    v_inc_b[c] = (
                        propagate_wave(pert, dt, cut.delay_s, cut.skin, cut.dielectric)
                        + v_out_a_dc[c]
                    )
                else:
                    emitted_b[c] = max(
                        emitted_b[c], float(np.max(np.abs(v_out_wave - v_out_b_dc[c])))
                    )
                    v_out_b_next[c] = v_out_wave
            for out_idx, node in solver.spec.output_targets:
                out[out_idx] = solved[solver.obs_index[node]]

        x_new = np.concatenate(
            [
                propagate_wave(
                    v_out_b_next[m] - v_out_b_dc[m],
                    dt,
                    cuts[m].delay_s,
                    cuts[m].skin,
                    cuts[m].dielectric,
                )
                + v_out_b_dc[m]
                for m in range(n_cuts)
            ]
        )
        residual = x_new - x
        # Group cuts by cable stage so quiet channels at the same stage share
        # the active channel's amplitude scale, while keeping each stage
        # independent of downstream amplifier gain. Cuts touching an ngspice
        # sub-block also allow a sub-nanovolt absolute floor (1e-9 V, 1000x
        # below ngspice's default VNTOL) so unexcited nonlinear branches do not
        # stall convergence on solver jitter.
        ngspice_abs_tol = 1e-9
        cut_diffs = np.empty(n_cuts, dtype=np.float64)
        stage_scales: dict[str, float] = {}
        for m in range(n_cuts):
            sl = slice(m * bins, (m + 1) * bins)
            cut_diffs[m] = float(np.max(np.abs(residual[sl])))
            cut_swing = float(np.max(np.abs(x_new[sl] - v_out_b_dc[m])))
            own_scale = max(cut_swing, emitted_a[m], emitted_b[m])
            sname = cuts[m].stage_name
            stage_scales[sname] = max(stage_scales.get(sname, 0.0), own_scale)

        cut_scales = np.empty(n_cuts, dtype=np.float64)
        wave_rel = 0.0
        max_wave_diff = float(np.max(cut_diffs))
        for m in range(n_cuts):
            cut = cuts[m]
            cut_ngspice = (
                solvers[cut.left_block].linear is None
                or solvers[cut.right_block].linear is None
            )
            abs_tol = ngspice_abs_tol if cut_ngspice else 0.0
            eff_scale = max(stage_scales[cut.stage_name], 1e-15) + abs_tol / tol
            cut_scales[m] = eff_scale
            wave_rel = max(wave_rel, float(cut_diffs[m]) / eff_scale)

        has_ngspice = any(s.linear is None for s in solvers)
        out_swing = float(np.max(np.abs(out - v_out_dc[:, None])))
        out_eff_scale = max(out_swing, 1e-15) + (
            ngspice_abs_tol / tol if has_ngspice else 0.0
        )
        if prev_out is None:
            out_rel = 0.0 if max_wave_diff == 0.0 else math.inf
        else:
            out_rel = float(np.max(np.abs(out - prev_out))) / out_eff_scale
        rel = max(wave_rel, out_rel)
        if rel <= tol:
            if not np.isfinite(out).all():
                raise RuntimeError("Nonfinite inline cable transient response")
            return out
        prev_out = out.copy()

        x_hist.append(x.copy())
        r_hist.append(residual.copy())
        if len(x_hist) > 5:
            x_hist.pop(0)
            r_hist.pop(0)
        if iteration >= 3 and rel > 0.5 * last_rel:
            scale_vec = np.repeat(cut_scales, bins)
            mixed = _anderson_mix(x_hist, r_hist, scale_vec)
            x = x_new if mixed is None else mixed
        else:
            x = x_new
        last_rel = rel

    raise RuntimeError(
        f"Inline cable transient did not converge after {max_iters} iterations "
        f"(relative residual {last_rel:.3g})"
    )


def dc_outputs(chain, electrodes, circuit, cable=None):
    """Exact steady-state DC operating point [V] of each output in
    ``circuit.outputs`` with all input currents at zero."""
    if cable is not None and inline_cables(chain):
        raise ValueError(
            "An inline cable requires a separate load and cannot be combined "
            "with a terminal cable"
        )
    losses: dict[str, tuple[float, float]] = {}
    lines, output_nodes = _chain(chain, circuit, cable, line_losses=losses)
    if losses:
        header, blocks, cuts = _partition_lossy_inline(chain, circuit)
        v_out_dc, _, _ = _dc_operating_point(
            header, blocks, cuts, len(circuit.outputs)
        )
        return v_out_dc
    mna = linear_mna.assemble(lines[1:], output_nodes)
    if mna is not None:
        return mna.dc_solution()[mna.out]
    zeros = np.zeros((len(electrodes), 2), dtype=np.float64)
    return solve(chain, electrodes, 1e-11, zeros, circuit, cable)[:, 0]


def solve(
    chain, electrodes, dt, currents, circuit, cable=None, *, compress_zeros=False
):
    """Output voltages [V] on the bins of the induced currents, shape
    (outputs, bins), in the order of circuit.outputs, on the load of each
    output. The arguments are those of write_netlist."""
    currents = np.atleast_2d(np.asarray(currents, dtype=np.float64))
    if cable is not None and inline_cables(chain):
        raise ValueError(
            "An inline cable requires a separate load and cannot be combined "
            "with a terminal cable"
        )
    losses: dict[str, tuple[float, float]] = {}
    lines, outputs = _chain(chain, circuit, cable, line_losses=losses)
    if losses:
        return _solve_lossy_inline(
            chain, electrodes, dt, currents, circuit, compress_zeros=compress_zeros
        )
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
