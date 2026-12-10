"""The solved field that a run of a device takes.

Fields are in <project>/field: the one of the device as it is in that folder,
those of a scanned irradiation flux in folders inside it. run.json of each
records the flux, what the solve read from the device, and what is solved.
"""

import importlib.util
import json
import math
from pathlib import Path

from raser.supports.paths import project_path

from .assets import voltage_label
from .reading import changed

NODE_RECORD = "node.json"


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
        expected = ("tdr", "lifetime") if available else ("none",)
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


def _flux(record):
    """The flux a field was solved at: its option, else that of its device."""
    asked = record["options"]["irradiation_flux"]
    if asked is not None:
        return float(asked)
    irradiation = record["files"]["device"].get("irradiation", {})
    return float(irradiation.get("irradiation_flux", 0))


def _device_name(record):
    """The name of the device a node.json record was solved for, as its read noted it."""
    return record.get("read", {}).get("attributes", {}).get("det_name", "<device>")


def solved_field(my_d, voltage, irradiation_flux, mode):
    """The folder of the field of `my_d` at this flux, found in this mode,
    that holds the potential and the weighting field at this bias. An error
    says what is missing."""
    root = project_path("field")
    again = f"raser field {my_d.det_name} -bias {voltage} --mode {mode}"
    # The options of a solve are in run.json, what it read and solved in node.json.
    records = {
        path.parent: {**json.loads(path.read_text()), **record_of(path.parent)}
        for path in [root / "run.json", *sorted(root.glob("*/run.json"))]
        if path.is_file()
    }
    at_flux = {
        folder: record
        for folder, record in records.items()
        if "options" in record
        and _flux(record) == float(irradiation_flux)
        and record["options"].get("mode") == mode
    }
    if not at_flux:
        have = sorted(
            {(_flux(record), str(record["options"].get("mode"))) for record in records.values() if "options" in record}
        )
        raise FileNotFoundError(
            f"no {mode} field of {my_d.det_name} at the irradiation flux {irradiation_flux:g} "
            f"in {root} (flux and mode of those solved: {have}); "
            f"solve it with `{again} -irr {irradiation_flux:g}`"
        )
    # Of those, the one solved for the device as it is now; the first when none was.
    differing_in = {
        folder: changed(record["read"], my_d) if "read" in record else ["nothing solved yet"]
        for folder, record in at_flux.items()
    }
    folder = next((folder for folder, differing in differing_in.items() if not differing), next(iter(at_flux)))
    record, differing = at_flux[folder], differing_in[folder]
    if differing:
        raise ValueError(
            f"the field in {folder} was solved for another device ({', '.join(differing)}); "
            f"solve it again with `{again}`"
        )
    solved = record.get("solved", {})
    if float(voltage) not in solved.get("potential", []):
        raise FileNotFoundError(
            f"the field in {folder} is not solved at {voltage} V "
            f"(solved at: {solved.get('potential', [])}); solve it with `{again}`"
        )
    if float(voltage) not in solved.get("weighting", []):
        raise FileNotFoundError(
            f"the field in {folder} has no weighting field at {voltage} V "
            f"(solved at: {solved.get('weighting', [])}); solve it with `{again} -wf`"
        )
    return folder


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
    point = json.loads((folder / f"{float(voltage)}V.cv.json").read_text())
    return float(point["specific_capacitance_pF"]) * float(point["area_factor"]) * 1e-12


def solved_undepleted(folder, voltage, area_cm2):
    """The undepleted bulk of a device at this bias, as the field in `folder`
    gives it: (resistance [Ohm], capacitance [F]) of that layer for the area
    `area_cm2` [cm^2] the caller gives, or None when the device is fully
    depleted. An error says what is missing."""
    record = record_of(folder)
    solved = record.get("solved", {}).get("undepleted", [])
    if float(voltage) not in solved:
        raise FileNotFoundError(
            f"the field in {folder} has no undepleted bulk at {voltage} V (solved at: {solved}): "
            f"solve it with `raser field {_device_name(record)} -bias {voltage}`"
        )
    layer = json.loads((folder / f"{float(voltage)}V.undepleted.json").read_text())
    if not layer["undepleted_width_um"]:
        return None
    return (
        float(layer["specific_resistance_ohm_cm2"]) / area_cm2,
        float(layer["specific_capacitance_pF"]) * area_cm2 * 1e-12,
    )
