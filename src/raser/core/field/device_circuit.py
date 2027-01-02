"""The circuit of a device in the SPICE netlist: a planar one with one read-out electrode, and several."""

import math
import numbers
from dataclasses import dataclass, replace

from ..device.geometry import source_names

# the temperature of the circuit in ngspice [C], which the dtemp of a resistor
# counts from (ngspice User's Manual, "Resistors")
CIRCUIT_TEMPERATURE_C = 27.0


@dataclass(frozen=True)
class DeviceCircuit:
    """The circuit of a device as it stands in the netlist: once, for all electrodes.

    lines : SPICE lines of its elements. Ground is node 0.
    sources : for each electrode a current is induced on, by its name, the
        two nodes (from, to) of its induced current source.
    outputs : for each read-out, by its name, the node its first amplifier
        stage reads. The read-outs may be other than the electrodes of the
        currents: those of a resistive layer are its strips, the currents
        are those of its RC nodes.
    alike : groups of outputs that have the same circuit behind each of
        them, so that their noise is the same: one noise spectrum, that of
        the middle output of the group, serves the whole group. An output in
        no group has a spectrum of its own.

    The node names ``in<k>_<j>`` and ``out<k>`` belong to the stages.
    """

    lines: tuple[str, ...]
    sources: dict[str, tuple[str, str]]
    outputs: dict[str, str]
    alike: tuple[tuple[str, ...], ...] = ()


def device_temperature_k(value):
    """The temperature of a device [K] as a float; ValueError unless value is
    a finite positive number. A bool or a string is not a number here."""
    if (
        isinstance(value, bool)
        or not isinstance(value, numbers.Real)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(
            f"The device temperature must be a finite positive number in K, not {value!r}"
        )
    return float(value)


def resistor(name, first, second, ohm, temperature_k=None):
    """SPICE line of a resistor of a device, between the nodes first and
    second. Its thermal noise is at temperature_k [K]; None: at the circuit
    temperature. ngspice 41 takes the temperature of that noise from dtemp
    alone, the difference from the circuit temperature."""
    line = f"{name} {first} {second} {ohm:.9g}"
    if temperature_k is None:
        return line
    difference_c = device_temperature_k(temperature_k) - (CIRCUIT_TEMPERATURE_C + 273.15)
    return f"{line} dtemp={difference_c:.17g}"


def planar_circuit(
    electrode,
    depleted_capacitance_f,
    back="0",
    bias_resistance_ohm=None,
    coupling_capacitance_f=None,
    temperature_k=None,
):
    """DeviceCircuit of a planar device with one read-out electrode.

    electrode : name of the read-out electrode.
    depleted_capacitance_f : capacitance of the depleted layer [F].
    back : node at the back of the depleted layer: ground "0" for a fully
        depleted device, otherwise "undepleted", the one node all read-out
        electrodes share. The caller lays the resistance and the capacitance
        of the undepleted layer in parallel between it and ground.
    bias_resistance_ohm : resistance on the device from the electrode to its
        bias, which is ground for the signal [Ohm]. None: there is none.
    coupling_capacitance_f : capacitance on the device between the electrode
        and the read-out [F]. None: the electrode itself is read out. It
        needs the bias resistance, or the electrode has no DC potential.
    temperature_k : temperature of the bias resistance, as resistor takes it.

    The induced current is that of the depleted layer alone, with the
    undepleted layer taken as a conductor, and its source lies across the
    depleted layer. A positive current flows into the electrode.
    """
    if temperature_k is not None:
        # also where there is no resistor to carry it
        device_temperature_k(temperature_k)
    if coupling_capacitance_f is not None and bias_resistance_ohm is None:
        raise ValueError(
            "A coupling capacitance needs a bias resistance: without it the "
            "electrode has no DC potential"
        )
    return _planar_cell(
        electrode, depleted_capacitance_f, back, bias_resistance_ohm, coupling_capacitance_f, temperature_k
    )


def _planar_cell(electrode, depleted_capacitance_f, back, bias_resistance_ohm, coupling_capacitance_f, temperature_k):
    """One position. Other positions on the same implant can supply its DC path."""
    pad = f"{electrode}_pad"
    lines = [f"C{electrode}_depleted {pad} {back} {depleted_capacitance_f:.9g}"]
    if bias_resistance_ohm is not None:
        lines.append(
            resistor(
                f"R{electrode}_bias", pad, "0", bias_resistance_ohm, temperature_k
            )
        )
    output = pad
    if coupling_capacitance_f is not None:
        output = f"{electrode}_port"
        lines.append(
            f"C{electrode}_coupling {pad} {output} {coupling_capacitance_f:.9g}"
        )
    return DeviceCircuit(
        lines=tuple(lines),
        sources={electrode: (back, pad)},
        outputs={electrode: output},
    )


def strip_array(shunts, mutual, back, bias_ohm, coupling_f, temperature_k, rc, line_ohm):
    """Build the transverse network at each y and link sites along each conductor.

    shunts maps each strip to its implant/metal depletion capacitances,
    the two shunts to omitted neighbours [F], and whether it ends a row.
    line_ohm gives the end-to-end implant and metal resistances. With direct
    contact the implant and metal share each node and only the metal conducts
    along the strip in this approximation.
    """
    segments = rc["segments"] if rc else 0
    if rc and coupling_f is None and line_ohm[0] is not None:
        raise ValueError("A separate implant requires coupling_capacitance_pF or a positive field coupling")
    if rc and coupling_f is not None:
        if not math.isfinite(coupling_f) or coupling_f <= 0:
            raise ValueError("electrode_rc needs a finite positive coupling capacitance")
        if line_ohm[0] is None:
            raise ValueError("A separate metal requires electrode_rc.implant_resistance_ohm_per_cm")
    if coupling_f is not None and bias_ohm is None:
        raise ValueError("A coupling capacitance needs a bias resistance")
    names = {e: source_names(e, segments + 1) if rc else [e] for e in shunts}
    bias = segments if rc and rc.get("bias_end") == "high" else 0
    readout = segments if rc and rc["readout_end"] == "high" else 0
    sections = []
    for k in range(segments + 1):
        share = (0.5 if k in (0, segments) else 1.0) / segments if rc else 1.0
        parts, cells, metals, omitted = [], [], [], []
        for electrode, (implant_f, metal_f, left_i, left_m, last) in shunts.items():
            name = names[electrode][k]
            cell = _planar_cell(
                name, implant_f * share, back, bias_ohm if k == bias else None,
                None if coupling_f is None else coupling_f * share, temperature_k,
            )
            cells.append(cell)
            pad, port = cell.sources[name][1], cell.outputs[name]
            if metal_f is not None:
                metals.append(f"C{name}_port_depleted {port} {back} {metal_f * share:.9g}")
            for suffix, node, farad in (("", pad, left_i), ("_port", port, left_m)):
                if farad > 0:
                    omitted.append(f"C{name}{suffix}_left_out {node} 0 {farad * share:.9g}")
            if last:
                parts.append(row_of_electrodes(cells, *([v * share for v in group] for group in mutual)))
                cells = []
        section = side_by_side(parts)
        sections.append(replace(section, lines=section.lines + tuple(metals + omitted)))
    if not rc:
        return sections[0]

    lines = [line for section in sections for line in section.lines]
    sources = {}
    outputs = {}
    for electrode, sites in names.items():
        pads, ports = [], []
        for name, section in zip(sites, sections, strict=True):
            sources[name] = section.sources[name]
            pads.append(sources[name][1])
            ports.append(section.outputs[name])
        outputs[electrode] = ports[readout]
        for nodes, ohm in zip((pads, ports), line_ohm, strict=True):
            if ohm is None:
                continue
            for a, b in zip(nodes, nodes[1:]):
                lines.append(resistor(f"R{a}_line", a, b, ohm / segments, temperature_k))
    return DeviceCircuit(tuple(lines), sources, outputs)


def behind_metal(circuit, resistance_ohm, temperature_k=None):
    """`circuit` read out at one end of its strips: every output lies behind
    the resistance [Ohm] the metal of a strip has from there, on `<name>_end`."""
    return replace(
        circuit,
        lines=circuit.lines + tuple(
            resistor(f"R{name}_metal", node, f"{name}_end", resistance_ohm, temperature_k)
            for name, node in circuit.outputs.items()
        ),
        outputs={name: f"{name}_end" for name in circuit.outputs},
    )


def side_by_side(circuits):
    """DeviceCircuit of the electrodes of several circuits with nothing
    between them: the charge induced on one reaches no other."""
    lines: list[str] = []
    sources: dict = {}
    outputs: dict = {}
    for circuit in circuits:
        twice = sorted(sources.keys() & circuit.sources.keys())
        if twice:
            raise ValueError(f"The electrodes {twice} stand in two circuits")
        lines.extend(circuit.lines)
        sources.update(circuit.sources)
        outputs.update(circuit.outputs)
    return DeviceCircuit(lines=tuple(lines), sources=sources, outputs=outputs)


def row_of_electrodes(circuits, between_f, metals_f=(), metal_to_pad_f=()):
    """DeviceCircuit of the electrodes of a row, each with the circuit it has
    by itself, and the capacitances between them.

    circuits : DeviceCircuit of each electrode, one electrode each, in their
        order along the row.
    between_f : capacitance [F] between two electrodes of the row that are
        one, two, ... places apart. Electrodes further apart than it reaches
        have none between them.
    metals_f, metal_to_pad_f : the same between the metals two electrodes are
        read out from, and from the metal of one to the other electrode
        itself. None unless the read-outs are such metals.

    The capacitance `between_f` lies between the electrodes themselves, before
    a coupling capacitance to the read-out.
    """
    row = side_by_side(circuits)
    electrodes = list(row.sources)
    if len(electrodes) != len(circuits):
        raise ValueError("Every circuit of a row has one electrode")
    lines = list(row.lines)
    for apart, farad in enumerate(between_f, start=1):
        for first, second in zip(electrodes, electrodes[apart:]):
            lines.append(
                f"C{first}_{second} {row.sources[first][1]} "
                f"{row.sources[second][1]} {farad:.9g}"
            )
    for apart, (metals, metal_to_pad) in enumerate(zip(metals_f, metal_to_pad_f, strict=True), start=1):
        for first, second in zip(electrodes, electrodes[apart:]):
            pads = [row.sources[name][1] for name in (first, second)]
            ports = [row.outputs[name] for name in (first, second)]
            lines += [
                f"C{first}_port_{second}_port {ports[0]} {ports[1]} {metals:.9g}",
                f"C{first}_port_{second} {ports[0]} {pads[1]} {metal_to_pad:.9g}",
                f"C{first}_{second}_port {pads[0]} {ports[1]} {metal_to_pad:.9g}",
            ]
    return DeviceCircuit(lines=tuple(lines), sources=row.sources, outputs=row.outputs)
