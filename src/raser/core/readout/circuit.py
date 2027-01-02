"""Parse front-end amplifier SPICE subcircuits and write them back as SPICE.

Each stage is parsed from its `.cir` file into a dictionary of ports,
elements (plain SI numbers under their designators), and external models for
chain assembly and netlist generation.
"""

import hashlib
import math
import re
from pathlib import Path

from raser.core.field.device_circuit import CIRCUIT_TEMPERATURE_C
from raser.supports.paths import component_path

from .cable import Cable, cable_of, component_of_snapshot, read_cable_snapshot

# what an element is, by the quantity it carries: the letter SPICE knows it by
KINDS = {"ohm": "R", "farad": "C", "henry": "L", "volt": "V"}
QUANTITIES = {letter: quantity for quantity, letter in KINDS.items()}
# SPICE scale factors. Try "meg" and "mil" before "m".
SCALES = {
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "mil": 25.4e-6,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
    "a": 1e-18,
}
NUMBER = re.compile(r"([-+]?\d*\.?\d+(?:e[-+]?\d+)?)(meg|mil|[tgkmunpfa])?[a-z]*", re.I)


def spice_number(text):
    """Value of a SPICE number such as 3.3n, 1MEG, 47U, 3k or 2.25: the
    letters after the scale factor are a unit and carry no meaning."""
    match = NUMBER.fullmatch(text)
    if match is None:
        raise ValueError(f"{text!r} is not a SPICE number")
    scale = SCALES[match.group(2).lower()] if match.group(2) else 1.0
    return float(match.group(1)) * scale


def read_subcircuit_text(name, text, source=None):
    """Description, as subcircuit takes it, of the stage named ``name`` in
    SPICE text ``text``."""
    label = str(name) if source is None else str(source)
    inside = False
    ports = None
    elements = {}
    models = []
    for raw in text.splitlines():
        line = raw.split(";")[0].strip()
        words = line.split()
        if not inside:
            if words[:2] and words[0].lower() == ".subckt" and words[1] == name:
                inside = True
                ports = words[2:]
            elif line and not line.startswith("*"):
                models.append(raw)
            continue
        if not line or line.startswith("*"):
            continue
        if words[0].lower() == ".ends":
            inside = False
            continue
        letter = words[0][0].upper()
        if letter == "X":
            elements[words[0]] = {"model": words[-1], "nodes": words[1:-1]}
        elif letter == "E" and len(words) == 6:
            elements[words[0]] = {
                "between": words[1:3],
                "follows": words[3:5],
                "gain": spice_number(words[5]),
            }
        elif letter == "R" and len(words) == 5 and words[4].lower() == "noisy=0":
            elements[words[0]] = {
                "between": words[1:3],
                "ohm": spice_number(words[3]),
                "noiseless": True,
            }
        elif (
            letter == "R" and len(words) == 5 and words[4].lower().startswith("dtemp=")
        ):
            elements[words[0]] = {
                "between": words[1:3],
                "ohm": spice_number(words[3]),
                "dtemp": spice_number(words[4].split("=", 1)[1]),
            }
        elif (letter in QUANTITIES and len(words) == 4) or (
            letter == "V" and len(words) == 5 and words[3].lower() == "dc"
        ):
            elements[words[0]] = {
                "between": words[1:3],
                QUANTITIES[letter]: spice_number(words[-1]),
            }
        else:
            raise ValueError(f"Cannot read the element {line!r} of {label}")
    if ports is None or len(ports) not in (1, 2):
        raise ValueError(
            f"{label} has to hold .subckt {name} with the nodes in, or in and out"
        )
    description: dict = {
        "ports": dict(zip(("in", "out"), ports)),
        "elements": elements,
    }
    if models:
        description["models"] = models
    return description


def read_subcircuit(path):
    """Description, as subcircuit takes it, of the stage in a SPICE file.

    The stage is the subcircuit named like the file, with the nodes in, or in
    and out. Its elements may be resistors, capacitors, inductors, DC voltage
    sources, voltage-controlled voltage sources and instances of other
    subcircuits; the SPICE name of an element is its designator. Everything else in the file, the other subcircuits and
    their models, goes into "models" as it is written.
    """
    path = Path(path)
    return read_subcircuit_text(
        path.stem, path.read_text(encoding="utf-8"), source=path
    )


def read_chain_texts(parts):
    """Chain, as spice.solve takes it, from ``[(part_name, text, source), ...]``
    already read into memory: each leading part must be a two-port stage and
    the final part must be a one-port load."""
    *stage_items, load_item = list(parts)
    stages: dict = {}
    for place, (part_name, text, source) in enumerate(stage_items, start=1):
        stage = (
            text
            if isinstance(text, Cable)
            else read_subcircuit_text(part_name, text, source=source)
        )
        if not isinstance(stage, Cable) and "out" not in stage["ports"]:
            raise ValueError(
                f"{source} has no output: it can only be the load, the last of "
                f"the chain, not its part {place} of {len(parts)}"
            )
        name, number = part_name, 1
        while name in stages:
            number += 1
            name = f"{part_name}_{number}"
        stages[name] = stage
    load_name, load_text, load_source = load_item
    load = read_subcircuit_text(load_name, load_text, source=load_source)
    if "out" in load["ports"]:
        raise ValueError(
            f"{load_source} is the last of the chain and has to be a load, with "
            "the node in alone"
        )
    return {"stages": stages, "load": load}


def read_chain(paths):
    """Chain, as spice.solve takes it, of the stages in the SPICE files paths,
    from the device to the load: each stage on the output of the one before,
    the last file the load. The load alone is the device read out as it is.

    A stage is known in the chain by the name of its file; where that name
    is already taken in the chain, by the name and the first number from 2
    that frees it: Gali52, then Gali52_2.
    """
    items = [
        (Path(path).stem, Path(path).read_text(encoding="utf-8"), Path(path))
        for path in paths
    ]
    return read_chain_texts(items)


def chain_paths(name):
    """(part_name, path) for each stage and load of `name`, joined by "+"."""
    parts = str(name).split("+")
    return [(part, component_path("afe", f"{part}.cir")) for part in parts]


def named_chain(name, *, outputs=()):
    """Chain, as spice.solve takes it, that a name puts together: the names
    of its stages from the device to the load, joined by "+", the last one the
    load, such as Gali52+Gali52+Termination50. Each is a SPICE file among the
    afe components. For noise analysis an amplifier object can also
    specify inline cable sections, resolved against actual output names."""
    if not isinstance(name, dict):
        return read_chain([path for _, path in chain_paths(name)])
    settings = dict(name)
    sequence = settings.pop("name", None)
    if not isinstance(sequence, str) or not sequence:
        raise ValueError("readout.amplifier needs a nonempty name")
    parts = sequence.split("+")
    if parts[-1] == "cable":
        raise ValueError("A cable must precede the load")
    items: list[tuple] = []
    number = 0
    outputs = tuple(outputs)
    for part in parts:
        if part != "cable":
            path = component_path("afe", f"{part}.cir")
            items.append((part, path.read_text(encoding="utf-8"), path))
            continue
        number += 1
        key = "cable" if number == 1 else f"cable_{number}"
        section = settings.pop(key, None)
        if not isinstance(section, dict) or set(section) != {"name", "length_m"}:
            raise ValueError(f"{key} needs a name and length_m")
        if not isinstance(section["name"], str) or not section["name"]:
            raise ValueError(f"{key} needs a nonempty component name")
        lengths = section["length_m"]
        if len(outputs) == 1 and not isinstance(lengths, dict):
            lengths = {outputs[0]: lengths}
        if not outputs or not isinstance(lengths, dict):
            raise ValueError(f"{key}.length_m needs a length per output")
        line = cable_of({"cable": {**section, "length_m": lengths}}, key, outputs)
        items.append((part, line, key))
    chain = read_chain_texts(items)
    for stage, elements in settings.items():
        if (
            not isinstance(elements, dict)
            or not elements
            or isinstance(chain["stages"].get(stage), Cable)
        ):
            raise ValueError(f"Invalid amplifier setting {stage}")
        amplifier_overrides(
            chain,
            sequence,
            {
                f"readout.amplifier.{stage}.{key}": value
                for key, value in elements.items()
            },
        )
    return chain


def afe_has_inline_cable(afe):
    """Whether an ``afe`` snapshot or runtime chain includes an inline cable stage."""
    if not isinstance(afe, dict):
        return False
    return any(
        isinstance(stage, Cable)
        or (isinstance(stage, dict) and stage.get("cable") is True)
        for stage in afe.get("stages", {}).values()
    )


def _is_cable_stage(stage):
    return isinstance(stage, Cable) or (
        isinstance(stage, dict) and stage.get("cable") is True
    )


def _non_negative_length(value, address):
    number = _finite_value(value, address)
    if number < 0:
        raise ValueError(
            f"{address} must be a finite non-negative number in m, not {value!r}"
        )
    return number


def read_afe_texts(sequence, items, digests):
    """Build an ``afe`` snapshot dict from already-read ``(part, text, source)``
    entries and their SHA-256 ``digests`` without re-reading ``.cir`` files
    from disk. Inline ``cable`` entries have ``part == "cable"``."""
    sequence = str(sequence)
    if not items:
        raise ValueError("Amplifier chain is empty")
    if items[-1][0] == "cable":
        raise ValueError("A cable must precede the load")
    if not any(part == "cable" for part, _, _ in items):
        chain = read_chain_texts(items)
        return {
            "name": sequence,
            "sha256": dict(digests),
            **chain,
        }

    stages: dict = {}
    *stage_items, load_item = items
    total = len(items)
    for place, (part, text, src_path) in enumerate(stage_items, start=1):
        if part == "cable":
            stage_obj: dict = {"cable": True, "component": None, "length_m": None}
        else:
            stage_obj = read_subcircuit_text(part, text, source=src_path)
            if "out" not in stage_obj["ports"]:
                raise ValueError(
                    f"{src_path} has no output: it can only be the load, the last of "
                    f"the chain, not its part {place} of {total}"
                )
        stage_name, number = part, 1
        while stage_name in stages:
            number += 1
            stage_name = f"{part}_{number}"
        stages[stage_name] = stage_obj

    load_part, load_text, load_src = load_item
    load = read_subcircuit_text(load_part, load_text, source=load_src)
    if "out" in load["ports"]:
        raise ValueError(
            f"{load_src} is the last of the chain and has to be a load, with "
            "the node in alone"
        )
    return {
        "name": sequence,
        "sha256": dict(digests),
        "stages": stages,
        "load": load,
    }


def read_afe(name):
    """Snapshot of the front-end amplifier chain `name` for run.json and
    node.json: its "name", "sha256" mapping each unique `.cir` component name
    to the SHA-256 hex digest of its `.cir` file bytes, and the parsed
    "stages" and "load" from read_chain. Inline ``cable`` parts are recorded
    as JSON placeholders populated via ``set_afe_element_value`` with their
    component snapshot (including ``sha256``) and ``length_m``. Each unique
    `.cir` component is read from disk once and reused across repeated stages
    as independent dicts so per-stage overrides remain isolated. Content
    enters the fingerprint; file paths do not."""
    sequence = str(name)
    parts = sequence.split("+")
    if parts[-1] == "cable":
        raise ValueError("A cable must precede the load")
    digests: dict[str, str] = {}
    cached: dict[str, tuple[str, Path]] = {}
    items: list[tuple[str, str, Path | None]] = []
    for part in parts:
        if part == "cable":
            items.append(("cable", "", None))
            continue
        if part not in cached:
            path_obj = Path(component_path("afe", f"{part}.cir"))
            raw_bytes = path_obj.read_bytes()
            digests[part] = hashlib.sha256(raw_bytes).hexdigest()
            cached[part] = (raw_bytes.decode("utf-8"), path_obj)
        text, src_path = cached[part]
        items.append((part, text, src_path))
    return read_afe_texts(sequence, items, digests)


def validate_afe_cables(
    afe, outputs=None, *, address="readout.amplifier", det_name=None
):
    """Validate every inline cable stage inside an ``afe`` snapshot before
    jobs start or before constructing runtime ``Cable`` instances."""
    if not isinstance(afe, dict):
        return
    out_list = None if outputs is None else list(outputs)
    for stage_name, stage in afe.get("stages", {}).items():
        if not (isinstance(stage, dict) and stage.get("cable") is True):
            continue
        comp_snap = stage.get("component")
        if not isinstance(comp_snap, dict) or not comp_snap.get("name"):
            raise ValueError(
                f"{address}.{stage_name}.name is missing: give a cable component name"
            )
        comp = component_of_snapshot(comp_snap)
        raw_len = stage.get("length_m")
        if raw_len is None:
            raise ValueError(
                f"{address}.{stage_name}.length_m is missing: give a cable length in m"
            )
        if isinstance(raw_len, dict):
            if not raw_len:
                raise ValueError(
                    f"{address}.{stage_name}.length_m is missing: give a cable length in m"
                )
            for ch, val in raw_len.items():
                _non_negative_length(val, f"{address}.{stage_name}.length_m.{ch}")
            if out_list is not None:
                missing = [ch for ch in out_list if ch not in raw_len]
                if missing:
                    target = f" of {det_name}" if det_name else ""
                    raise ValueError(
                        f"{address}.{stage_name}.length_m.{missing[0]} is missing: "
                        f"give a cable length in m for each output{target} ({out_list})"
                    )
                unknown = [ch for ch in raw_len if ch not in out_list]
                if unknown:
                    target = f" of {det_name}" if det_name else ""
                    raise ValueError(
                        f"{address}.{stage_name}.length_m has unknown channels {unknown}; "
                        f"the outputs{target} are {out_list}"
                    )
                line = Cable(comp, {ch: float(raw_len[ch]) for ch in out_list})
                for ch in out_list:
                    line.line_parameters(ch)
            else:
                line = Cable(comp, {ch: float(v) for ch, v in raw_len.items()})
                for ch in raw_len:
                    line.line_parameters(ch)
        else:
            length = _non_negative_length(raw_len, f"{address}.{stage_name}.length_m")
            if out_list is not None:
                if len(out_list) != 1:
                    target = f" of {det_name}" if det_name else ""
                    raise ValueError(
                        f"{address}.{stage_name}.length_m needs a length per output{target} "
                        f"({out_list}), not a single number"
                    )
                Cable(comp, {out_list[0]: length}).line_parameters(out_list[0])
            else:
                Cable(comp, {"_probe": length}).line_parameters("_probe")


def chain_from_afe(afe, outputs, *, address="readout.amplifier", det_name=None):
    """Build a runtime amplifier chain ``{"stages": ..., "load": ...}`` from
    an ``afe`` snapshot, converting inline cable stage dicts into ``Cable``
    instances mapped onto ``outputs``."""
    out_list = list(outputs)
    if not afe_has_inline_cable(afe):
        return {"stages": afe["stages"], "load": afe["load"]}
    validate_afe_cables(afe, out_list, address=address, det_name=det_name)
    stages = {}
    for stage_name, stage in afe["stages"].items():
        if isinstance(stage, dict) and stage.get("cable") is True:
            comp = component_of_snapshot(stage["component"])
            raw_len = stage["length_m"]
            if isinstance(raw_len, dict):
                lengths = {ch: float(raw_len[ch]) for ch in out_list}
            else:
                lengths = {out_list[0]: float(raw_len)}
            stages[stage_name] = Cable(comp, lengths)
        else:
            stages[stage_name] = stage
    return {"stages": stages, "load": afe["load"]}


def serializable_chain(chain):
    """JSON-serializable representation of a runtime ``chain`` (converting
    any ``Cable`` stage objects into plain dicts for cache keys and node
    fingerprints)."""
    if not afe_has_inline_cable(chain):
        return chain
    stages = {}
    for stage_name, stage in chain["stages"].items():
        if isinstance(stage, Cable):
            comp = stage.component
            stages[stage_name] = {
                "cable": True,
                "component": {
                    "name": comp.name,
                    "impedance_ohm": comp.impedance_ohm,
                    "velocity": comp.velocity,
                    "skin": comp.skin,
                    "dielectric": comp.dielectric,
                },
                "length_m": dict(stage.length_m),
            }
        else:
            stages[stage_name] = stage
    return {"stages": stages, "load": chain["load"]}


_ELEMENT_QUANTITIES = ("ohm", "farad", "henry", "volt", "gain")


def _finite_value(value, address):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{address}: {value!r} is not a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{address}: {value!r} is not a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{address}: {value!r} is not a finite number")
    return number


def _locate_afe_element(afe, steps, address, amplifier_name=None):
    """Locate ``(element_dict, quantity_key)`` inside an amplifier chain or
    ``read_afe`` snapshot for ``steps == (stage_name, element_name)``."""
    label = address or ".".join(("readout.amplifier", *steps))
    if len(steps) != 2:
        raise ValueError(
            f"{label}: give a value inside an amplifier as "
            "readout.amplifier.<stage>.<element>=<value>"
        )
    stage_name, element_name = steps
    chain_name = afe.get("name", "") if amplifier_name is None else amplifier_name
    load_stem = str(chain_name).split("+")[-1]
    if stage_name in ("load", load_stem) and stage_name not in afe["stages"]:
        elements = afe["load"]["elements"]
        place = f"the load {load_stem}" if load_stem else "the load"
    elif stage_name in afe["stages"]:
        stage = afe["stages"][stage_name]
        if _is_cable_stage(stage):
            raise ValueError(f"{label}: a cable has no adjustable SPICE elements")
        elements = stage["elements"]
        place = f"the stage {stage_name}"
    else:
        names = [k for k, v in afe["stages"].items() if not _is_cable_stage(v)]
        stages = ", ".join([*names, *([load_stem] if load_stem else [])])
        raise ValueError(
            f"{label}: the chain has the stages {stages}, not {stage_name}"
        )
    if element_name not in elements:
        raise ValueError(f"{label}: {place} has no element {element_name}")
    element = elements[element_name]
    quantities = [q for q in _ELEMENT_QUANTITIES if q in element]
    if len(quantities) != 1:
        raise ValueError(
            f"{label}: the element {element_name} of {place} carries no single value to change"
        )
    return element, quantities[0]


def _cable_stage_get(stage, rest, label):
    if len(rest) == 1 and rest[0] == "name":
        comp = stage.get("component")
        return comp.get("name") if isinstance(comp, dict) else None
    if len(rest) == 1 and rest[0] == "length_m":
        return stage.get("length_m")
    if len(rest) == 2 and rest[0] == "length_m":
        lengths = stage.get("length_m")
        return lengths.get(rest[1]) if isinstance(lengths, dict) else None
    raise ValueError(
        f"{label}: a cable stage accepts only 'name' and 'length_m', not {'.'.join(rest)}"
    )


def _cable_stage_set(stage, rest, value, label):
    if len(rest) == 1 and rest[0] == "name":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label} must be a cable component name, not {value!r}")
        stage["component"] = read_cable_snapshot(value)
        return
    if len(rest) == 1 and rest[0] == "length_m":
        if isinstance(stage.get("length_m"), dict):
            raise ValueError(
                f"{label}: cannot mix scalar and per-channel cable lengths"
            )
        stage["length_m"] = _non_negative_length(value, label)
        return
    if len(rest) == 2 and rest[0] == "length_m":
        channel = rest[1]
        current = stage.get("length_m")
        if current is None:
            current = {}
            stage["length_m"] = current
        if not isinstance(current, dict):
            raise ValueError(
                f"{label}: cannot mix scalar and per-channel cable lengths"
            )
        current[channel] = _non_negative_length(value, label)
        return
    raise ValueError(
        f"{label}: a cable stage accepts only 'name' and 'length_m', not {'.'.join(rest)}"
    )


def afe_element_value(afe, steps, address="", *, amplifier_name=None):
    """Read the unique SI numeric value of ``<stage>.<element>``, or inline
    cable ``name`` / ``length_m``, from an amplifier chain or ``read_afe``
    snapshot."""
    label = address or ".".join(("readout.amplifier", *steps))
    if steps and steps[0] in afe.get("stages", {}):
        stage = afe["stages"][steps[0]]
        if isinstance(stage, dict) and stage.get("cable") is True:
            return _cable_stage_get(stage, list(steps[1:]), label)
    element, quantity = _locate_afe_element(afe, steps, address, amplifier_name)
    return element[quantity]


def set_afe_element_value(afe, steps, value, address="", *, amplifier_name=None):
    """Update the unique SI numeric value of ``<stage>.<element>``, or inline
    cable ``name`` / ``length_m``, in an amplifier chain or ``read_afe``
    snapshot."""
    label = address or ".".join(("readout.amplifier", *steps))
    if steps and steps[0] in afe.get("stages", {}):
        stage = afe["stages"][steps[0]]
        if isinstance(stage, dict) and stage.get("cable") is True:
            _cable_stage_set(stage, list(steps[1:]), value, label)
            return
    element, quantity = _locate_afe_element(afe, steps, label, amplifier_name)
    element[quantity] = _finite_value(value, label)


def subcircuit(name, stage):
    """SPICE text of ``.subckt <name> <ports>``.

    stage["ports"] names the nodes the stage is reached by: "in", and "out"
    for a stage that has one. Ground is node "0".
    stage["elements"] holds the elements under their designators:
        {"between": [node, node], "ohm": R}       resistor [Ohm]
        {"between": [node, node], "ohm": R, "noiseless": True}
                                                  resistance without thermal
                                                  noise, "noisy=0" in SPICE: an
                                                  impedance that feedback makes
        {"between": [node, node], "ohm": R, "dtemp": D}
                                                  resistor whose thermal noise
                                                  is D [C] above the circuit
                                                  temperature
        {"between": [node, node], "farad": C}     capacitor [F]
        {"between": [node, node], "henry": L}     inductor [H]
        {"between": [plus, minus], "volt": V}     DC voltage source [V]
        {"between": [plus, minus], "follows": [plus, minus], "gain": G}
                                                  source of G times the voltage
                                                  between the nodes it follows
        {"model": subcircuit, "nodes": [...]}     an instance of a subcircuit
                                                  that stage["models"] holds

    stage["models"], SPICE lines of other subcircuits and models, is not part
    of the text: it stands once in the netlist, outside every subcircuit.
    """
    ports = stage["ports"]
    if ports.get("out") == ports["in"]:
        # ngspice takes such a subcircuit without a word and gives zero behind it
        raise ValueError(
            f"The stage {name} has the node {ports['in']} as input and as output; "
            "give the output a node of its own"
        )
    lines = [
        f".subckt {name} "
        + " ".join(ports[port] for port in ("in", "out") if port in ports)
    ]
    for designator, element in stage["elements"].items():
        if "model" in element:
            nodes = " ".join(element["nodes"])
            lines.append(f"X_{designator} {nodes} {element['model']}")
            continue
        if "gain" in element:
            nodes = " ".join(element["between"] + element["follows"])
            lines.append(f"E_{designator} {nodes} {element['gain']:.9g}")
            continue
        quantities = [quantity for quantity in KINDS if quantity in element]
        if len(quantities) != 1:
            raise ValueError(
                f"Element {designator} of {name} has to carry one of "
                f"{list(KINDS)}, a gain or a model, not {sorted(element)}"
            )
        (quantity,) = quantities
        first, second = element["between"]
        noise = " noisy=0" if element.get("noiseless") else ""
        if noise and quantity != "ohm":
            raise ValueError(
                f"Element {designator} of {name} is noiseless: only a resistor can be"
            )
        if "dtemp" in element:
            noise += f" dtemp={element['dtemp']:.17g}"
        lines.append(
            f"{KINDS[quantity]}_{designator} {first} {second} "
            f"{element[quantity]:.9g}{noise}"
        )
    lines.append(f".ends {name}")
    return "\n".join(lines) + "\n"


def finite(value, address, positive=False):
    """The number `value` of the setting `address`; finite, and above zero
    when `positive`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{address} must be a finite number, not {value!r}")
    if not math.isfinite(value) or (positive and value <= 0):
        raise ValueError(
            f"{address} must be a finite{' positive' if positive else ''} number, not {value!r}"
        )
    return float(value)


def chain_at(chain, kelvin, *, from_device=False):
    """Apply the temperature [K] to noisy resistors on a copy of the chain.

    A circuit with models or external elements keeps its original temperature
    when using the device default. An explicit override requires every stage
    and the load to support resistor temperature offsets.
    """
    setting = "device.temperature" if from_device else "readout.amplifier_temperature_K"
    reference = CIRCUIT_TEMPERATURE_C + 273.15
    difference = finite(kelvin, setting, positive=True) - reference

    for name, stage in (*chain["stages"].items(), ("load", chain["load"])):
        if isinstance(stage, Cable) or (
            isinstance(stage, dict) and stage.get("cable") is True
        ):
            continue
        if "models" in stage or any("model" in e for e in stage["elements"].values()):
            if from_device:
                return chain
            raise ValueError(
                f"{setting}: the stage {name} has device models, X instances or "
                "content outside its subcircuit. Omit this setting"
            )

    def at(name, stage):
        if isinstance(stage, Cable) or (
            isinstance(stage, dict) and stage.get("cable") is True
        ):
            return stage
        elements = {}
        for designator, element in stage["elements"].items():
            if "ohm" in element and not element.get("noiseless"):
                dtemp = element.get("dtemp", 0.0) + difference
                finite(
                    reference + dtemp,
                    f"{setting}: temperature in K of {name}.{designator}",
                    positive=True,
                )
                element = {**element, "dtemp": dtemp}
            elements[designator] = element
        return {**stage, "elements": elements}

    return {
        "stages": {name: at(name, stage) for name, stage in chain["stages"].items()},
        "load": at("load", chain["load"]),
    }


def amplifier_overrides(chain, amplifier_name, overrides):
    """Change the element values of the chain addressed as
    readout.amplifier.<stage>.<element>=<SI value>.

    The final load stage may be addressed either by its .cir stem name (matching
    `docs/cn/core/readout.md`) or by `"load"`. A ``None`` value keeps the file
    default after validating the stage and element address.
    """
    prefix = "readout.amplifier."
    for address, value in overrides.items():
        if not address.startswith(prefix):
            continue
        steps = address[len(prefix) :].split(".")
        if value is None:
            afe_element_value(chain, steps, address, amplifier_name=amplifier_name)
            continue
        set_afe_element_value(
            chain, steps, value, address, amplifier_name=amplifier_name
        )
