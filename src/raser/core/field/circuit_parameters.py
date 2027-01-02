"""Circuit of a device and its values, taken from its device and its field."""

import dataclasses
import json
import logging
import math
from pathlib import Path

import numpy as np
from scipy.linalg import toeplitz

from ..device.geometry import layout_rows, mesh_axes, outside_opening
from ..model.constants import VACUUM_PERMITTIVITY_F_PER_CM
from ..model.constants import VACUUM_PERMITTIVITY_F_PER_M
from ..model.material import Material
from . import implanted_aluminium
from .assets import field_pickle_path
from .assets import weighting_contacts
from .resistive_layer import resistive_grid
from .resistive_layer import electrode_grid
from .resistive_layer import resistive_row
from .device_circuit import behind_metal
from .device_circuit import device_temperature_k
from .device_circuit import planar_circuit
from .device_circuit import resistor
from .device_circuit import strip_array
from .device_circuit import side_by_side
from .solved import solved_undepleted
from .solved import record_of

VACUUM_PERMITTIVITY_F_M = VACUUM_PERMITTIVITY_F_PER_M
VACUUM_PERMITTIVITY_F_CM = VACUUM_PERMITTIVITY_F_PER_CM

# An LCR meter measures the capacitance between strips at this frequency.
PORT_FREQUENCY_HZ = 1e5

logger = logging.getLogger(__name__)


def undepleted_area_cm2(my_d):
    """Area [cm^2] the undepleted layer of the field is taken over: the area
    factor of a device of one dimension, l_x l_y of one of two or three."""
    if int(my_d.dimension) == 1:
        return float(my_d.device_dict.get("area_factor", 1.0))
    # l_x and l_y are in um
    return float(my_d.l_x) * float(my_d.l_y) * 1e-8


def junction_capacitance(my_d, solved_f=None):
    """Capacitance [F] of the depleted layer under one read-out electrode, and
    where it is from, for the record of the run:

    "device file" : explicit capacitance_pF of the device file;
    "field" : solved_f, the capacitance [F] the field gives at the bias of the
        run, as field_circuit takes it, when the device file has none;
    "parallel plate" : the estimate of the device from its read-out area and
        its thickness, taken when there is neither.
    """
    if "capacitance_pF" in my_d.device_dict:
        return float(my_d.device_dict["capacitance_pF"]) * 1e-12, "device file"
    if solved_f is not None:
        return float(solved_f), "field"
    estimate_pf = my_d.capacitance
    if estimate_pf is None:
        raise ValueError(
            f"{my_d.det_name} has no capacitance: its device file gives none, "
            "its field was not asked for one, and the device has no estimate"
        )
    return float(estimate_pf) * 1e-12, "parallel plate"


def bias_and_coupling(my_d):
    """Bias resistance [Ohm] and coupling capacitance [F] the device file
    gives for one read-out electrode, bias_resistance_ohm and
    coupling_capacitance_pF. None for one the device does not have: its
    electrodes are then biased, or read out, directly."""
    bias_ohm = my_d.device_dict.get("bias_resistance_ohm")
    coupling_pf = my_d.device_dict.get("coupling_capacitance_pF")
    return (
        None if bias_ohm is None else float(bias_ohm),
        None if coupling_pf is None else float(coupling_pf) * 1e-12,
    )


def metal_resistance(my_d):
    """Resistance [Ohm] of the metal of a strip as its read-out at one end
    sees it, a third of that along the strip: of a line of resistance and
    capacitance, open at its far end. None when the device file gives no
    metal_resistance_ohm_per_cm."""
    ohm_per_cm = my_d.device_dict.get("metal_resistance_ohm_per_cm")
    if ohm_per_cm is None:
        return None
    if not my_d.is_strip:
        raise ValueError(f"{my_d.det_name} has no strips for metal_resistance_ohm_per_cm")
    return float(ohm_per_cm) * _strip_length_cm(my_d) / 3


def _strip_length_cm(my_d):
    """Length [cm] of a strip: the area factor of a device laid out in rows."""
    if "electrode_rc" in my_d.device_dict:
        start, end = my_d.device_dict["electrode_rc"]["y_um"][0]
        return (end - start) * 1e-4
    if layout_rows(my_d):
        return float(my_d.device_dict["area_factor"])
    return float(my_d.l_y) * 1e-4


def _refuse_top_level_bias_and_coupling(my_d):
    """Refuse a top-level bias resistance, coupling capacitance or metal
    resistance on a device with a resistive layer: its own keys give them."""
    given = [
        key
        for key in ("bias_resistance_ohm", "coupling_capacitance_pF", "metal_resistance_ohm_per_cm")
        if my_d.device_dict.get(key) is not None
    ]
    if given:
        raise ValueError(
            f"{my_d.det_name} writes {', '.join(given)} with resistive_layer; the "
            "coupling of a resistive layer is resistive_layer.coupling and its "
            "contacts to ground are resistive_layer.grounded"
        )


def undepleted_layer_of(my_d, solved=None):
    """Resistance [Ohm] and capacitance [F] of the layer the bias does not
    deplete, under one read-out electrode, and where they are from, for the
    record of the run. None and None for a fully depleted device.

    "device file" : undepleted_resistance_ohm and undepleted_capacitance_pF
        of the device file;
    "field" : solved, the two the field gives at the bias of the run, taken
        when the device file has neither.
    """
    keys = ("undepleted_resistance_ohm", "undepleted_capacitance_pF")
    given = [key for key in keys if key in my_d.device_dict]
    if len(given) == 1:
        raise ValueError(
            f"{my_d.det_name} gives {given[0]} alone: the undepleted layer "
            f"has both {keys[0]} and {keys[1]}"
        )
    if given:
        return (
            float(my_d.device_dict[keys[0]]),
            float(my_d.device_dict[keys[1]]) * 1e-12,
        ), "device file"
    if solved is not None:
        resistance_ohm, capacitance_f = solved
        return (float(resistance_ohm), float(capacitance_f)), "field"
    return None, None


# The unit of the capacitances the weighting field of a mesh of each dimension
# stores, which the area factor of the device makes farad. A copy of
# solver_section.CAPACITANCE_UNIT, which this module cannot import.
WEIGHTING_CAPACITANCE_UNIT = {1: "F/cm^2", 2: "F/cm", 3: "F"}


def weighting_capacitance(folder, my_d):
    """The weighting-field capacitance [F] of every weighting contact.

    Devices with ``capacitance_pF`` return ``None`` without reading a file.
    """
    if "capacitance_pF" in my_d.device_dict:
        return None
    paths = {
        contact: field_pickle_path(
            Path(folder) / "weightingfield" / contact,
            "Capacitance",
            my_d.voltage,
        ).with_suffix(".json")
        for contact in weighting_contacts(my_d.device_dict)
    }
    missing = next((path for path in paths.values() if not path.is_file()), None)
    if missing is not None:
        solved = record_of(folder).get("solved", {}).get("weighting", [])
        if float(my_d.voltage) in solved:
            raise ValueError(
                f"the field node {folder} solved the weighting field at "
                f"{my_d.voltage} V, but {missing.name} is missing from {missing}; "
                f"solve it again with `raser field {my_d.det_name} -wf` or "
                f"re-import it with `raser field {my_d.det_name} -ext <TDR file>`"
            )
        return None
    unit = WEIGHTING_CAPACITANCE_UNIT[int(my_d.dimension)]
    factor = (
        _strip_length_cm(my_d)
        if "electrode_rc" in my_d.device_dict and my_d.is_strip and mesh_axes(my_d) == ("z", "x")
        else float(my_d.device_dict.get("area_factor", 1.0))
    )
    capacitance = {}
    for contact, path in paths.items():
        stored = json.loads(path.read_text(encoding="utf-8"))
        if stored["unit"] != unit:
            raise ValueError(
                f"{path} gives the capacitance in {stored['unit']}; a mesh of "
                f"{my_d.det_name} of {my_d.dimension} dimensions has it in {unit}"
            )
        capacitance[contact] = float(stored["total"]) * factor
    return capacitance


def field_circuit(folder, my_d):
    """What the solved field in `folder` gives the circuit of a device at its
    bias, as device_circuit takes it: (row, solved_f, solved_undepleted).

    row : for a row of strips that repeats one read-out electrode, the
        capacitances of one strip the weighting field stored,
        weightingfield/<electrode>/Capacitance_<bias>V.json; None for other
        devices, whose field stores none, and for one with a resistive layer.
    solved_f : for a device that is not such a row, the capacitance [F] of
        its read-out electrodes, as weighting_capacitance gives them; for one
        with a resistive layer, the single capacitance [F] of
        resistive_layer.contact from weighting_capacitance. None where the
        field has none there, and the device keeps its estimate.
    solved_undepleted : for a device whose mesh runs along its depth z, the
        resistance and capacitance of the bulk the bias leaves undepleted
        over the area undepleted_area_cm2 gives, as solved.solved_undepleted
        gives them, None when it depletes all; None for a mesh that does not
        run along z, which stores no undepleted bulk, and for a device file
        that gives the layer itself, which undepleted_layer_of checks first.
    """
    row = None
    if (
        my_d.is_strip
        and len(my_d.read_out_contact) == 1
        and my_d.read_ele_num > 1
        and "resistive_layer" not in my_d.device_dict
    ):
        electrode = my_d.read_out_contact[0]["name"]
        path = field_pickle_path(
            Path(folder) / "weightingfield" / electrode, "Capacitance", my_d.voltage
        ).with_suffix(".json")
        if not path.is_file():
            raise FileNotFoundError(
                f"the field in {folder} has no capacitances between the strips of "
                f"{my_d.det_name} at {my_d.voltage} V: {path} is missing, and the "
                "readout of a row of strips needs it. A field solved by raser "
                f"stores it with its weighting field: `raser field {my_d.det_name} "
                "-wf`. A field imported from TCAD (-ext) does not store inter-strip "
                "row couplings, so a repeated strip row from an imported field "
                "cannot be read out"
            )
        stored = json.loads(path.read_text(encoding="utf-8"))
        if "neighbours_coupled" not in stored:
            raise ValueError(
                f"the field in {folder} has no inter-strip capacitances "
                f"(neighbours_coupled) for the strip row of {my_d.det_name} at "
                f"{my_d.voltage} V in {path}; solve the weighting field with "
                f"`raser field {my_d.det_name} -wf` so the stitched row stores them"
            )
        row = stored
    capacitance = None
    if row is None:
        by_contact = weighting_capacitance(folder, my_d)
        if by_contact is not None and "resistive_layer" in my_d.device_dict:
            (capacitance,) = by_contact.values()
        else:
            capacitance = by_contact
    undepleted = None
    if "z" in mesh_axes(my_d) and undepleted_layer_of(my_d)[1] != "device file":
        undepleted = solved_undepleted(
            Path(folder), my_d.voltage, undepleted_area_cm2(my_d)
        )
    return row, capacitance, undepleted


def part_of_row(
    my_d, electrodes, hit, margin, solved_f=None, row=None, solved_undepleted=None
):
    """The circuit of a part of a row of strips around the strips `hit`, as
    device_circuit builds it for those strips alone: from the first to the
    last strip hit, by their names among electrodes, the strips of the row
    in their order along it, and `margin` strips more on each side, as far
    as the row goes.

    The strips of the row outside the part are on virtual ground: a strip
    of the part has its capacitance to them on ground, and their depleted
    layers lie between the shared node of the undepleted layer of the whole
    device and ground, as device_circuit takes them with `rest` and `first`.
    """
    if "electrode_rc" in my_d.device_dict:
        hit = {source.rsplit("_rc", 1)[0] for source in hit}
    places = [list(electrodes).index(name) for name in hit]
    first = max(min(places) - margin, 0)
    last = min(max(places) + margin, len(electrodes) - 1)
    names = list(electrodes[first : last + 1])
    circuit, _ = device_circuit(
        my_d,
        names,
        solved_f,
        row=row,
        solved_undepleted=solved_undepleted,
        rest=len(electrodes) - len(names),
        first=first,
    )
    return circuit


def device_circuit(
    my_d, electrodes, solved_f=None, row=None, solved_undepleted=None, rest=0, first=0
):
    """DeviceCircuit of the read-out electrodes of a device, and the values it
    is made of, for the record of the run.

    electrodes : names of the read-out electrodes, those of the currents, in
        their order along the row.
    solved_f : as junction_capacitance takes it.
    row : None, or what the field stored of the capacitances of one strip of
        a row at the bias of the run, Capacitance_<bias>V.json: "total", the
        capacitance of the strip to all other electrodes, and "to", its parts,
        of which "neighbour<n>" is that to the two strips n places away
        together, all in F per cm of strip; "neighbours_coupled", the number
        of places up to which strips are coupled. It takes the place of
        solved_f.
    solved_undepleted : as undepleted_layer_of takes it.
    rest : with row, the number of strips of the row that are not in this
        circuit, all on virtual ground.
    first : with rest, the place in the row of the first strip of this
        circuit.

    Without row every electrode has the junction capacitance to the back of
    its depleted layer, and no capacitance to another. With row the strips up to
    neighbours_coupled places apart have theirs between them, and the rest of
    the capacitance of a strip lies across its depleted layer: the back, the
    strips further away and those beyond the ends of the row, which are not
    read out.
    The back of the depleted layer is ground for a fully depleted device;
    otherwise it is the node "undepleted", which all electrodes share, with
    the resistance and the capacitance of the undepleted layer of the whole
    device between it and ground. With row and rest, every strip has the
    capacitance across its depleted layer that it has at its place in the
    whole row: a strip of this circuit has its capacitance to the strips
    left out between itself and ground, and the strips left out have theirs
    across their depleted layers between that node and ground.
    A row read out from metals has "metal" in what the field stored: the
    metal of a strip is then a node of its own, with its part of the
    capacitances, and "coupling" is the coupling capacitance of a device file
    that gives none.
    Every electrode has the bias resistance and the coupling capacitance of
    the device file, as bias_and_coupling gives them, and is read out behind
    the resistance of its metal, as metal_resistance gives it. Without row every
    electrode has the same circuit, alike for its noise. In a row the strips
    at least neighbours_coupled places from both ends have the same circuit;
    nearer the ends the strips the same number of places from either end
    mirror each other: those are alike.
    Every resistor is at the temperature of the device file.
    The record says what the circuit does not have.
    """
    temperature_k = device_temperature_k(my_d.device_dict["temperature"])
    bias_ohm, coupling_f = bias_and_coupling(my_d)
    coupling_from = "device file"
    rc = my_d.device_dict.get("electrode_rc")
    metal_ohm = None if rc else metal_resistance(my_d)
    line_ohm = None
    if rc and my_d.is_strip:
        length = _strip_length_cm(my_d)
        implant = rc.get("implant_resistance_ohm_per_cm")
        line_ohm = (None if implant is None else implant * length,
                    my_d.device_dict["metal_resistance_ohm_per_cm"] * length)
    ports = None
    undepleted, undepleted_from = undepleted_layer_of(my_d, solved_undepleted)
    back = "0" if undepleted is None else "undepleted"
    if row is None:
        if isinstance(solved_f, dict) and "capacitance_pF" not in my_d.device_dict:
            solved_value = (
                solved_f[my_d.read_out_contact[0]["name"]]
                if len(my_d.read_out_contact) == 1
                else None
            )
            farad_by_electrode = {
                electrode: junction_capacitance(
                    my_d, solved_f[electrode] if solved_value is None else solved_value
                )[0]
                for electrode in electrodes
            }
            source = "field"
        else:
            farad, source = junction_capacitance(my_d, solved_f)
            farad_by_electrode = {electrode: farad for electrode in electrodes}
        if rc and any(not math.isfinite(c) or c <= 0 for c in farad_by_electrode.values()):
            raise ValueError("electrode_rc needs a finite positive junction capacitance per electrode")
        if line_ohm:
            shunts: dict[str, tuple[float, float | None, float, float, bool]] = {
                e: (c, None, 0, 0, True) for e, c in farad_by_electrode.items()
            }
            circuit = strip_array(shunts, ((), (), ()), back, bias_ohm, coupling_f, temperature_k, rc, line_ohm)
        elif rc:
            size = (my_d.p_x, my_d.p_y)
            contact = (rc["contact"] if "contact" in rc
                       else outside_opening(rc["grid"], size, rc["opening_radius_um"]))
            circuit = side_by_side(
                electrode_grid(e, rc["grid"], size, contact, rc["sheet_resistance"], c, back, temperature_k)
                for e, c in farad_by_electrode.items()
            )
        else:
            circuit = side_by_side(
                planar_circuit(e, c, back, bias_ohm, coupling_f, temperature_k)
                for e, c in farad_by_electrode.items()
            )
        between = None
    else:
        if not my_d.is_strip:
            raise ValueError(
                f"{my_d.det_name} is not a row of strips: the capacitances "
                "between its electrodes are not taken from a row"
            )
        if row["unit"] != "F/cm":
            raise ValueError(f"The capacitances of the row are in {row['unit']}")
        multirow = bool(layout_rows(my_d))
        length_cm = _strip_length_cm(my_d)
        farad, source = junction_capacitance(my_d, float(row["total"]) * length_cm)
        farad_by_electrode = {electrode: farad for electrode in electrodes}

        def to_a_strip(to):
            """The capacitances [F] to one strip 1, 2, ... places away."""
            return [
                0.5 * float(to[f"neighbour{apart}"]) * length_cm
                for apart in range(1, int(row["neighbours_coupled"]) + 1)
            ]

        between_f = to_a_strip(row["to"])
        metal = row.get("metal")
        if rc and metal is not None and coupling_f is None:
            coupling = metal.get("coupling")
            if type(coupling) not in (int, float) or not math.isfinite(coupling) or coupling <= 0:
                raise ValueError("electrode_rc needs a positive field coupling or coupling_capacitance_pF")
        metals_f = to_a_strip(metal["to"]) if metal else []
        metal_to_pad_f = to_a_strip(metal["to_implants"]) if metal else []
        # what is left between the implants
        pads_f = (
            [all_f - m - 2 * x for all_f, m, x in zip(between_f, metals_f, metal_to_pad_f)]
            if metal else between_f
        )
        metal_f = 0.0
        if metal:
            metal_f = (sum(metal["to"].values()) + sum(metal["to_implants"].values())) * length_cm
            if coupling_f is None:
                coupling_f, coupling_from = float(metal["coupling"]) * length_cm, "field"
        whole = len(electrodes) + rest
        width = my_d.x_ele_num if multirow else whole
        most_f = max(_to_others(between_f, place, width) for place in range(width))
        if not farad > most_f:
            raise ValueError(
                f"A strip of {my_d.det_name} has {farad} F in all, from the "
                f"{source}, and {most_f} F to the other strips, from the field"
            )
        # Resolve the shunts once per physical strip, before splitting any capacitance.
        shunts = {}
        for place, electrode in enumerate(electrodes):
            column = (first + place) % width
            in_row_f = _to_others(between_f, column, width)
            of_metal_f = (
                metal_f - _to_others(metals_f, column, width) - _to_others(metal_to_pad_f, column, width)
                if metal else 0.0
            )
            if not farad - in_row_f > of_metal_f:
                raise ValueError(
                    f"The strip {electrode} of {my_d.det_name} has {farad - in_row_f} F to the back, "
                    f"from the {source}, and its metal alone {of_metal_f} F, from the field"
                )
            left = min(column, place)
            right = min(width - 1 - column, len(electrodes) - 1 - place)

            def outside(parts):
                return sum(
                    _to_others(part, column, width) - _to_others(part, left, left + right + 1)
                    for part in parts
                )

            shunts[electrode] = (
                farad - in_row_f - of_metal_f, of_metal_f if metal else None,
                outside((pads_f, metal_to_pad_f)), outside((metals_f, metal_to_pad_f)), right == 0,
            )
        circuit = strip_array(
            shunts, (pads_f, metals_f, metal_to_pad_f), back, bias_ohm, coupling_f,
            temperature_k, rc, line_ohm,
        )
        between = {"farad": between_f, "from": "field"}
        if metal:
            between.update(metals_farad=metals_f, metal_to_implant_farad=metal_to_pad_f)
        if not rest and not rc:
            ports = {
                "farad_per_cm": between_ports(
                    pads_f, farad - 2 * sum(between_f), bias_ohm, coupling_f, metals_f, metal_to_pad_f, metal_f
                ) / length_cm,
                "frequency_hz": PORT_FREQUENCY_HZ,
            }
    if row is None:
        alike = tuple(
            tuple(
                electrode
                for electrode in electrodes
                if farad_by_electrode[electrode] == farad
            )
            for farad in dict.fromkeys(farad_by_electrode.values())
        )
    else:
        # how far a strip is from the nearer end, up to the reach of the
        # capacitances between strips
        reach = len(between_f)
        place_class = [
            min(place, len(electrodes) - 1 - place, (first + place) % width,
                width - 1 - (first + place) % width, reach)
            for place in range(len(electrodes))
        ]
        alike = tuple(
            tuple(e for e, c in zip(electrodes, place_class) if c == group)
            for group in sorted(set(place_class))
        )
    circuit = dataclasses.replace(circuit, alike=alike)
    if metal_ohm is not None:
        circuit = behind_metal(circuit, metal_ohm, temperature_k)
    if undepleted is not None:
        lines = _undepleted_lines(undepleted, temperature_k)
        if row is not None and rest > 0:
            rest_f = sum(
                farad - _to_others(between_f, place % width, width)
                for place in range(whole)
                if not first <= place < first + len(electrodes)
            )
            lines.append(f"C_undepleted_rest undepleted 0 {rest_f:.9g}")
        circuit = dataclasses.replace(circuit, lines=circuit.lines + tuple(lines))
        if not rest:  # once for the device, not for every part of its row
            _warn_undepleted(my_d, undepleted)
    values = {
        "junction_capacitance": {"farad": farad_by_electrode, "from": source},
        "between_electrodes": between,
        "bias_resistance": None if bias_ohm is None else {"ohm": bias_ohm},
        "coupling_capacitance": None if coupling_f is None else {"farad": coupling_f, "from": coupling_from},
        "metal_resistance": None if metal_ohm is None else {"ohm": metal_ohm},
        "between_ports": ports,
        "undepleted_layer": _undepleted_value(undepleted, undepleted_from),
    }
    if rc:
        values["electrode_rc"] = dict(rc)
        if line_ohm:
            values["electrode_rc"]["metal_resistance_ohm_per_cm"] = my_d.device_dict["metal_resistance_ohm_per_cm"]
    return circuit, values


def _to_others(between_f, place, strips):
    """Capacitance [F] of the strip at `place` of a row of `strips` to the
    others of that row, those in reach on either side: between_f as
    device_circuit has it."""
    return sum(between_f[:place]) + sum(between_f[: strips - 1 - place])


def between_ports(pads_f, back_f, bias_ohm, coupling_f, metals_f, metal_to_pad_f, metal_f):
    """Capacitance [F] of a read-out to the two next ones as an LCR meter at
    PORT_FREQUENCY_HZ measures it, in the middle of a long row: 1 V on the
    read-out, the two next ones on ground, where their current is measured,
    the further ones floating, and every electrode on ground through its bias
    resistance.

    pads_f, metals_f, metal_to_pad_f : capacitances [F] to one strip 1, 2, ...
        places away, as device_circuit has them.
    back_f : of a strip to all but those strips, its metal and its implant.
    metal_f : of a metal to all but its own implant; 0 without metals.
    """
    strips = max(41, 4 * len(pads_f) + 1)

    def to_each_other(part_f):
        return toeplitz([0.0, *part_f, *[0.0] * (strips - 1 - len(part_f))])

    metal_back_f = metal_f - 2 * (sum(metals_f) + sum(metal_to_pad_f))
    joined = to_each_other(pads_f)
    to_ground = np.full(strips, back_f - metal_back_f)
    if coupling_f is not None:
        across = to_each_other(metal_to_pad_f) + coupling_f * np.eye(strips)
        joined = np.block([[joined, across], [across, to_each_other(metals_f)]])
        to_ground = np.append(to_ground, np.full(strips, metal_back_f))
    omega = 2 * math.pi * PORT_FREQUENCY_HZ
    admittance = 1j * omega * (np.diag(joined.sum(axis=1) + to_ground) - joined)
    if bias_ohm is not None:
        admittance[range(strips), range(strips)] += 1 / bias_ohm
    middle = len(joined) - strips + strips // 2
    held = [middle, middle - 1, middle + 1]
    free = np.setdiff1d(np.arange(len(joined)), held)
    voltage = np.zeros(len(joined), dtype=complex)
    voltage[middle] = 1.0
    voltage[free] = np.linalg.solve(admittance[np.ix_(free, free)], -admittance[free, middle])
    return float((-(admittance[held[1:]] @ voltage).sum() / (1j * omega)).real)


def _undepleted_lines(undepleted, temperature_k):
    """SPICE lines of the undepleted layer of the whole device, its
    resistance [Ohm] at temperature_k [K] and capacitance [F] between the
    node "undepleted" and ground."""
    resistance_ohm, capacitance_f = undepleted
    return [
        resistor("R_undepleted", "undepleted", "0", resistance_ohm, temperature_k),
        f"C_undepleted undepleted 0 {capacitance_f:.9g}",
    ]


def _warn_undepleted(my_d, undepleted):
    """Warn that a device of two or three dimensions is not fully depleted:
    its undepleted layer, lumped on one node, is not right for the signals
    of the neighbours of the hit electrode."""
    if int(my_d.dimension) <= 1:
        return
    resistance_ohm, capacitance_f = undepleted
    tau_r_s = resistance_ohm * capacitance_f
    width_cm = (
        VACUUM_PERMITTIVITY_F_CM
        * Material(my_d.material).permittivity
        * undepleted_area_cm2(my_d)
        / capacitance_f
    )
    # l_z is in um
    thickness_cm = float(my_d.l_z) * 1e-4
    depleted_cm = thickness_cm - width_cm
    tau_0_s = tau_r_s * thickness_cm / depleted_cm if depleted_cm > 0 else math.inf
    logger.warning(
        "%s at %s V: depleted depth d0 = %.4g um, tau_r = %.4g ns, tau_0 = %.4g ns. "
        "The bias is low: the lumped undepleted layer is exact for the sum of all "
        "electrodes and for slow shaping on the hit electrode, not for the signals "
        "of the neighbours",
        my_d.det_name,
        my_d.voltage,
        depleted_cm * 1e4,
        tau_r_s * 1e9,
        tau_0_s * 1e9,
    )


def _undepleted_value(undepleted, undepleted_from):
    """The record of the undepleted layer of a run."""
    if undepleted is None:
        return None
    return {"ohm": undepleted[0], "farad": undepleted[1], "from": undepleted_from}


def sheet_resistance(my_d, chosen_ohm=None):
    """Resistance of a square [Ohm] of the resistive layer of a device, and
    where it is from, for the record of the run:

    "chosen" : chosen_ohm, a value the run is given in place of that of the
        device file, such as a point of a scan;
    "device file" : sheet_resistance [Ohm] of resistive_layer in the device
        file, a measured or a chosen value;
    "implanted layer" : that of the implanted aluminium, from implanted
        [cm^-2], thickness [um] and anneal [C] of resistive_layer, taken
        when the device file has no sheet_resistance.
    """
    layer = my_d.device_dict["resistive_layer"]
    if chosen_ohm is not None:
        return float(chosen_ohm), "chosen"
    if "sheet_resistance" in layer:
        return float(layer["sheet_resistance"]), "device file"
    return (
        implanted_aluminium.sheet_resistance(
            float(layer["implanted"]),
            float(layer["thickness"]) * 1e-4,
            float(layer["anneal"]),
            float(my_d.device_dict["temperature"]),
        ),
        "implanted layer",
    )


def device_row(my_d, rc_nodes, solved_f=None, sheet_ohm=None, solved_undepleted=None):
    """DeviceCircuit of the row of strips on the resistive layer of a device,
    and the values it is made of, for the record of the run.

    A resistive layer refuses the top-level bias_resistance_ohm,
    coupling_capacitance_pF and metal_resistance_ohm_per_cm keys.

    rc_nodes : names of the RC nodes of the layer, those of the currents, each as
        wide as the pitch of the device.
    solved_f : capacitance [F] of one RC node to the back, as
        junction_capacitance takes it.
    sheet_ohm : resistance of a square of the layer [Ohm] in place of that
        of the device, as sheet_resistance takes it.
    solved_undepleted : as undepleted_layer_of takes it. A device that is
        not fully depleted has the back of the depleted layer of every RC node
        on the node "undepleted", with its undepleted layer between that node
        and ground, as device_circuit has it.

    The strips are those of resistive_layer in the device file: for each its
    name with the numbers (from 0) of its first and last RC node. Its grounded
    contacts are given the same way. With coupling there, thickness [um] and
    permittivity of a dielectric under the strips, the strips are coupled
    through it to the layer, which goes on under them, as the pads of
    device_grid are.
    """
    _refuse_top_level_bias_and_coupling(my_d)
    temperature_k = device_temperature_k(my_d.device_dict["temperature"])
    layer = my_d.device_dict["resistive_layer"]
    farad, capacitance_from = junction_capacitance(my_d, solved_f)
    ohm, resistance_from = sheet_resistance(my_d, sheet_ohm)
    undepleted, undepleted_from = undepleted_layer_of(my_d, solved_undepleted)
    back = "0" if undepleted is None else "undepleted"
    width_m = float(my_d.p_x) * 1e-6
    length_m = float(my_d.l_y) * 1e-6
    strips = {
        name: tuple(span)
        for name, span in my_d.device_dict["resistive_layer"]["strips"].items()
    }
    grounded = {
        name: tuple(span)
        for name, span in my_d.device_dict["resistive_layer"]
        .get("grounded", {})
        .items()
    }
    per_area = farad / (width_m * length_m)
    if "coupling" in layer:
        # a row is a grid one RC node long along the strips
        coupling = _coupling_per_area(layer)
        circuit = resistive_grid(
            rc_nodes,
            (len(rc_nodes), 1),
            (width_m, length_m),
            ohm,
            per_area,
            {name: (first, last, 0, 0) for name, (first, last) in strips.items()},
            coupling,
            {name: [(first, last, 0, 0)] for name, (first, last) in grounded.items()},
            back=back,
            temperature_k=temperature_k,
        )
    else:
        coupling = None
        circuit = resistive_row(
            rc_nodes,
            width_m,
            length_m,
            ohm,
            per_area,
            strips,
            grounded,
            back=back,
            temperature_k=temperature_k,
        )
    if undepleted is not None:
        circuit = dataclasses.replace(
            circuit,
            lines=circuit.lines + tuple(_undepleted_lines(undepleted, temperature_k)),
        )
        _warn_undepleted(my_d, undepleted)
    values = {
        "rc_node_capacitance": {"farad": farad, "from": capacitance_from},
        "sheet_resistance": {"ohm": ohm, "from": resistance_from},
        "coupling_per_area_f_m2": coupling,
        "undepleted_layer": _undepleted_value(undepleted, undepleted_from),
    }
    return circuit, values


def _coupling_per_area(layer):
    """Capacitance per area [F / m^2] of the dielectric under the strips or
    pads of a resistive layer: coupling, its thickness [um] and permittivity."""
    return (
        VACUUM_PERMITTIVITY_F_M
        * float(layer["coupling"]["permittivity"])
        / (float(layer["coupling"]["thickness"]) * 1e-6)
    )


def device_grid(my_d, rc_nodes, solved_f=None, sheet_ohm=None, solved_undepleted=None):
    """DeviceCircuit of the pads on the resistive layer of a device, and the
    values it is made of, for the record of the run.

    A resistive layer refuses the top-level bias_resistance_ohm,
    coupling_capacitance_pF and metal_resistance_ohm_per_cm keys.

    rc_nodes : names of the RC nodes of the layer, those of the currents, x_ele_num
        by y_ele_num at the pitches of the device.
    solved_f : capacitance [F] of one RC node to the back, as
        junction_capacitance takes it.
    sheet_ohm : as device_row takes it.
    solved_undepleted : as device_row takes it.

    The pads and the grounded contacts are those of resistive_layer in the
    device file. With coupling there, thickness [um] and permittivity of the
    dielectric under the pads, the pads are coupled through it.
    """
    _refuse_top_level_bias_and_coupling(my_d)
    temperature_k = device_temperature_k(my_d.device_dict["temperature"])
    layer = my_d.device_dict["resistive_layer"]
    farad, capacitance_from = junction_capacitance(my_d, solved_f)
    ohm, resistance_from = sheet_resistance(my_d, sheet_ohm)
    widths_m = (float(my_d.p_x) * 1e-6, float(my_d.p_y) * 1e-6)
    coupling = _coupling_per_area(layer) if "coupling" in layer else None
    undepleted, undepleted_from = undepleted_layer_of(my_d, solved_undepleted)
    back = "0" if undepleted is None else "undepleted"
    circuit = resistive_grid(
        rc_nodes,
        (my_d.x_ele_num, my_d.y_ele_num),
        widths_m,
        ohm,
        farad / (widths_m[0] * widths_m[1]),
        {name: tuple(span) for name, span in layer["pads"].items()},
        coupling,
        {
            name: [tuple(span) for span in spans]
            for name, spans in layer.get("grounded", {}).items()
        },
        back=back,
        temperature_k=temperature_k,
    )
    if undepleted is not None:
        circuit = dataclasses.replace(
            circuit,
            lines=circuit.lines + tuple(_undepleted_lines(undepleted, temperature_k)),
        )
        _warn_undepleted(my_d, undepleted)
    values = {
        "rc_node_capacitance": {"farad": farad, "from": capacitance_from},
        "sheet_resistance": {"ohm": ohm, "from": resistance_from},
        "coupling_per_area_f_m2": coupling,
        "undepleted_layer": _undepleted_value(undepleted, undepleted_from),
    }
    return circuit, values


def device_circuit_of(my_d, electrodes, solved_f, row, undepleted, sheet_ohm):
    """Circuit and values of the device as its field gives them.

    A device with a resistive layer takes its RC cells from device_grid on a
    grid or device_row on a row; any other device takes device_circuit, with
    the capacitances between the strips of a row when the field gives them.
    One RC cell takes the part of the device capacitance that its area is of
    the device area.
    """
    if "resistive_layer" not in my_d.device_dict:
        return device_circuit(
            my_d, electrodes, solved_f, row=row, solved_undepleted=undepleted
        )
    build = device_grid if my_d.is_pixel else device_row
    share = float(my_d.p_x) / float(my_d.device_dict["l_x"])
    if my_d.is_pixel:
        share *= float(my_d.p_y) / float(my_d.device_dict["l_y"])
    return build(
        my_d,
        electrodes,
        None if solved_f is None else solved_f * share,
        sheet_ohm=sheet_ohm,
        solved_undepleted=undepleted,
    )
