"""Read the node record, capacitance, and undepleted-bulk outputs of a solved field."""

import importlib.util
import json
import math
from pathlib import Path

from .assets import bias_file_name
from .assets import voltage_label

NODE_RECORD = "node.json"
TCAD_TRAPPING_MODES = ("tdr", "lifetime")


def validate_tcad_trapping_mode(mode: str, *, option: str = "TCAD trapping") -> str:
    """Validate a TCAD trapping-rate import mode and return it."""
    if mode not in TCAD_TRAPPING_MODES:
        choices = " or ".join(repr(choice) for choice in TCAD_TRAPPING_MODES)
        raise ValueError(f"unsupported {option} mode {mode!r}: choose {choices}")
    return mode


def _object_without_repeated_keys(pairs, path):
    """A JSON object from `pairs`, refusing a key that its object writes more
    than once: the later value would otherwise win silently."""
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"{path}: the JSON key {key!r} is written more than once")
        seen[key] = value
    return seen


def load_json_record(path):
    """The JSON object in `path`, every object of it refusing a repeated key.
    A file that is not valid JSON or not an object raises a ValueError that
    names it."""
    path = Path(path)
    try:
        loaded = json.loads(
            path.read_text(),
            object_pairs_hook=lambda pairs: _object_without_repeated_keys(pairs, path),
        )
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"{path} is not valid JSON: {error}") from error
    if not isinstance(loaded, dict):
        raise ValueError(
            f"{path} holds a {type(loaded).__name__}, not a JSON object: "
            "the record of a field node is an object"
        )
    return loaded


def record_of(folder):
    """What node.json of the field node `folder` records: the axes of its
    files, what its solve read from the device and what it solved; {} when
    there is none."""
    record = Path(folder) / NODE_RECORD
    return load_json_record(record) if record.is_file() else {}


def trapping_records(record, path):
    """The trapping record of each bias of a field node.json `record`, by bias
    label, validated: {"-100": {"available": False, "source": "none"}, ...}.

    A record without a "trapping" entry holds fields of an earlier version,
    whose trapping rates are required as before, and gives {}. A "trapping"
    entry that is null is not a missing entry: it says nothing about the
    files, and is refused. Any other shape, a non-boolean "available" or a
    "source" that does not go with it is a ValueError that names `path`: a
    damaged record is never read as if it said something else.
    """
    if "trapping" not in record:
        return {}
    given = record["trapping"]
    if (
        not isinstance(given, dict)
        or set(given) != {"by_bias"}
        or not isinstance(given["by_bias"], dict)
    ):
        raise ValueError(
            f"{path}: its 'trapping' entry must be a table {{'by_bias': {{bias: record}}}}, "
            f"not {given!r}"
        )
    entries = {}
    named: dict[str, str] = {}
    for label, entry in given["by_bias"].items():
        try:
            bias = float(label)
        except (TypeError, ValueError):
            raise ValueError(
                f"{path}: the trapping record {label!r} is not named by a bias in volts"
            ) from None
        if not math.isfinite(bias):
            raise ValueError(
                f"{path}: the trapping record {label!r} is not named by a finite bias in volts"
            )
        # The label is the one of the files of the bias, so two keys that
        # write the same bias as one label name the same record: "57" and
        # "57.0", or a bias and the 12 significant digits its file keeps.
        normalized = voltage_label(bias)
        if normalized in named:
            raise ValueError(
                f"{path}: the trapping records {named[normalized]!r} and {label!r} "
                f"name the same bias, {normalized} V"
            )
        named[normalized] = label
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: the trapping record at {label} V is not an object: {entry!r}")
        available = entry.get("available")
        if not isinstance(available, bool):
            raise ValueError(
                f"{path}: the trapping record at {label} V has available={available!r}: "
                "expected true or false"
            )
        source = entry.get("source")
        expected = TCAD_TRAPPING_MODES if available else ("none",)
        if source not in expected:
            raise ValueError(
                f"{path}: the trapping record at {label} V has available={available} and "
                f"source={source!r}: expected one of {expected}"
            )
        entries[label] = {"available": available, "source": source}
    return entries


def trapping_record_at(record, voltage, path):
    """The trapping record of `voltage` in a field node.json `record`, or None
    when the record does not say: a field whose trapping rates are required.

    The bias is matched by its label, the one the files of the bias are named
    with, so that "57", "57.0" and 57 all find the same record and a bias of
    more digits than its file name keeps finds the file's own record."""
    wanted = voltage_label(voltage)
    for label, entry in trapping_records(record, path).items():
        if voltage_label(float(label)) == wanted:
            return entry
    return None


def trapping_by_bias(entries):
    """The "trapping" entry of node.json that holds `entries`, its records by
    bias label in ascending bias order."""
    return {
        "by_bias": {
            label: {"available": entries[label]["available"], "source": entries[label]["source"]}
            for label in sorted(entries, key=float)
        }
    }


# The full and the semi_fast mode of a field are solved with devsim.
HAS_DEVSIM = importlib.util.find_spec("devsim") is not None


def _device_name(record):
    """The name of the device a node.json record was solved for, as its read noted it."""
    return record.get("read", {}).get("attributes", {}).get("det_name", "<device>")


def solved_capacitance(folder, voltage):
    """The capacitance [F] of the device at this bias, as the field in
    `folder` gives it: the specific capacitance of the mesh times the area
    factor of the device. An error says what is missing."""
    record = record_of(folder)
    name = _device_name(record)
    solved = record.get("solved", {}).get("capacitance", [])
    if float(voltage) not in solved:
        raise FileNotFoundError(
            f"the field in {folder} has no capacitance at {voltage} V "
            f"(solved at: {solved}); solve it with `raser field {name} -cv {voltage}`"
        )
    point = json.loads((folder / bias_file_name(voltage, ".cv.json")).read_text())
    return float(point["specific_capacitance_pF"]) * float(point["area_factor"]) * 1e-12


def solved_undepleted(folder, voltage, area_cm2):
    """The undepleted bulk of a device at this bias, as the field in `folder`
    gives it: (resistance [Ohm], capacitance [F]) of that layer for the area
    `area_cm2` [cm^2] the caller gives, or None when the device is fully
    depleted. A bulk that is not recorded, or recorded without its file,
    raises FileNotFoundError saying what is missing and the two ways to it:
    the pair undepleted_resistance_ohm and undepleted_capacitance_pF of the
    device file, or the field made again in a fresh node, this one moved out of
    field/nodes/."""
    record = record_of(folder)
    name = _device_name(record)
    solved = record.get("solved", {}).get("undepleted", [])
    remedy = (
        f"give {name} both undepleted_resistance_ohm and undepleted_capacitance_pF, "
        "or make the field again in a fresh node: while this node holds the potential at "
        "this bias, the original command does not make its undepleted bulk again (it prints "
        "already solved once every requested subtask is done; a TCAD node takes its original "
        "import arguments), so first move this folder out of field/nodes/ to keep it (renamed "
        "in place, it can still be matched as the old node), "
        f"then run `raser field {name} -bias {voltage}` for a DEVSIM field, or import the "
        "original TDR file again for a TCAD field (a field made before the undepleted bulk "
        "was written lacks it)"
    )
    if float(voltage) not in solved:
        raise FileNotFoundError(
            f"the field in {folder} has no undepleted bulk at {voltage} V (solved at: {solved}): {remedy}"
        )
    path = folder / bias_file_name(voltage, ".undepleted.json")
    if not path.is_file():
        raise FileNotFoundError(
            f"the field in {folder} records an undepleted bulk at {voltage} V, but {path.name} is missing: {remedy}"
        )
    layer = json.loads(path.read_text())
    if not layer["undepleted_width_um"]:
        return None
    return (
        float(layer["specific_resistance_ohm_cm2"]) / area_cm2,
        float(layer["specific_capacitance_pF"]) * area_cm2 * 1e-12,
    )
