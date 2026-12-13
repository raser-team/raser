"""The field stage: the fields of a device, in work/<device>/field.

A field is a node, field/nodes/<node>/, named by the fingerprint of its
inputs: the settings of the field (the bias, the irradiation flux, the mode,
the linear solver, the TCAD file it imports and whether that is flipped) and
what the solve reads from the device, its solver settings among it. A node
with the same settings whose recorded reading the device still gives is the
field of a run; a run that has none solves one. A node that has its name is
not written over: the parts it lacks are added to it.
field/points/<point> links each point, named by the settings, to its node
now, and field/points.json is the table of them.
"""

import argparse
import copy
import errno
import hashlib
import json
import os
from pathlib import Path
from typing import IO
from typing import cast

from raser.core.device.build_device import Detector
from raser.core.device.build_device import SOLVER
from raser.core.device.build_device import device_json
from raser.core.device.build_device import validate_device_keys
from raser.core.field.assets import field_pickle_path
from raser.core.field.assets import weighting_contacts
from raser.core.field.reading import changed
from raser.core.field.solved import HAS_DEVSIM
from raser.lifecycle import nodes
from raser.lifecycle.slices import Shared
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import Workflow
from raser.lifecycle.workflow import active_project_root
from raser.lifecycle.workflow import execute
from raser.lifecycle.workflow import flat
from raser.lifecycle.workflow import make_shared
from raser.lifecycle.workflow import of_run
from raser.lifecycle.workflow import read_config
from raser.supports import paths
from raser.supports.paths import project_path
from raser.supports.paths import project_root_context

# The settings of the field a first `raser field <device>` writes into its
# config.json, those of the examples: solved in full, at the flux of the device.
FIRST_SETTINGS = {"field.mode": "full", "field.irradiation_flux": None}
_NOTED_CODE_DIFFS: set[tuple[Path, object, str]] = set()


def _note_code_differs(folder: Path | str, *, once: bool = False) -> None:
    """Print the code-version mismatch notice for a reused field node."""
    from raser.lifecycle.workflow import _commit

    folder_path = Path(folder)
    if not (folder_path / "node.json").is_file():
        return
    record = nodes.read(folder_path)
    code = _commit()
    if note := nodes.code_differs(record, code):
        if once:
            key = (folder_path.resolve(), record.get("code"), code)
            if key in _NOTED_CODE_DIFFS:
                return
            _NOTED_CODE_DIFFS.add(key)
        print(note)


def signal_device(device: dict, device_name: str | Path | None = None) -> Detector:
    """Build a device for field solving, induced current, or readout."""
    my_d = Detector(device["det_name"] if device_name is None else device_name, device)
    if my_d.direct_edep:
        raise ValueError(
            f"device {my_d.det_name!r} uses direct_edep: its measurement is deposited energy; "
            "field, current and readout require a signal device"
        )
    return my_d


def _solver(kwargs):
    """The settings of the solver: its own, with those the device file gives
    in "field": {"solver": ...} laid over them."""
    source = kwargs.get("det_name") or kwargs["_files"]["device"].get("det_name", "<device>")

    device = validate_device_keys(kwargs["_files"]["device"], source)

    def over(base, given):
        merged = dict(base)
        for key, value in given.items():
            both = isinstance(value, dict) and isinstance(merged.get(key), dict)
            merged[key] = over(merged[key], value) if both else value
        return merged

    return over(copy.deepcopy(SOLVER), device.get("field", {}).get("solver", {}))


def _bias(kwargs):
    """The bias the command asks for: its option, else the bias of the device."""
    if kwargs["bias"] is not None:
        return float(kwargs["bias"])
    return signal_device(kwargs["_files"]["device"], kwargs["det_name"]).voltage


def _solved(kwargs, asset, at):
    """Whether node.json of the field the parts write lists `asset` at `at` among what is solved."""
    record = Path(kwargs["_run_path"]) / "node.json"
    listed = json.loads(record.read_text()).get("solved", {}) if record.is_file() else {}
    return float(at) in listed.get(asset, [])


def _weighting_written(folder, device, bias):
    """Whether the weighting potential of every electrode it is solved for,
    and the capacitances of that electrode, Capacitance_<bias>V.json, are in
    the node `folder` at `bias`. A node solved before the capacitances were
    written has the potentials alone."""
    return all(
        path.is_file()
        for electrode in weighting_contacts(device)
        for path in (
            field_pickle_path(Path(folder) / "weightingfield" / electrode, "Potential", bias),
            field_pickle_path(Path(folder) / "weightingfield" / electrode, "Capacitance", bias).with_suffix(".json"),
        )
    )


def _effective_device(options, device):
    """Apply an optional bandgap_narrowing override from field/config.json to `device`."""
    if "bandgap_narrowing" not in options:
        return device
    return {**device, "bandgap_narrowing": options["bandgap_narrowing"]}


def _settings(options, device):
    """The settings of the field a command or a run of the chain asks for,
    that with what the solve reads name its node: the bias (that of the TCAD
    file for an imported field, else the one given, else the device's), the
    irradiation flux (the device's when none is given), the mode, the linear
    solver, the content of the TCAD file and whether it is flipped; and the
    field settings the experiment has of its own, options["own"], when it
    has any."""
    my_d = signal_device(_effective_device(options, device))
    if options.get("mode") is None:
        raise ValueError("config.json has no field.mode")
    bias = options.get("bias")
    if options.get("input") is not None:
        # devsim stays out of the command line until a solve needs it.
        from raser.core.field import tcad

        voltage = tcad.bias_of(options["input"], my_d.device_dict["bias"]["electrode"], bias)
    else:
        voltage = bias if bias is not None else my_d.voltage
    return nodes.canonical(
        {
            "voltage": float(voltage),
            "irradiation_flux": _flux_of_run(my_d, options),
            "mode": options["mode"],
            **settings(options),
            **({"own": options["own"]} if options.get("own") else {}),
        }
    )


def _nodes():
    return project_path("field", "nodes")


def find(settings, device):
    """The node of the field of `device` under these settings: a node that
    has its name, asked with them, whose recorded reading the device still
    gives, as `changed` compares it. None when there is none."""
    my_d = signal_device(device)
    for path in sorted(_nodes().glob("*/node.json")):
        if path.parent.name.endswith(".part"):
            continue  # still written, whatever its state says
        record = nodes.read(path.parent)
        if record.get("state") != "done" or record["inputs"]["settings"] != settings:
            continue
        read = record["inputs"]["read"]
        # A node solved before a solve noted the solver settings of the device,
        # "field" in its file, does not say which it was solved with.
        if settings["imported"] is None and "field" not in read["keys"]:
            continue
        if settings["imported"] is None and not _models_recorded(read):
            continue
        if not changed(read, my_d):
            return path.parent
    return None


def _models_recorded(read):
    """Whether a solved node says which mobility and bandgap narrowing models
    it was solved with: a node solved before the solve took them from the
    device does not."""
    attributes = read.get("attributes", {})
    return "mobility_model" in attributes and "bandgap_narrowing" in attributes


def _raw_bgn_name(device):
    """Bandgap narrowing label implied by the raw device dict without full validation."""
    if "bandgap_narrowing" in device:
        return device["bandgap_narrowing"]
    if (device.get("irradiation") or {}).get("irradiation_model") == "Schwandt":
        return "Slotboom"
    return None


def point_name(settings, device, options=None):
    """The name of the point of the field under these settings: the bias
    and the field settings the experiment has of its own always, the
    bandgap narrowing when overridden away from the device's, the flux when
    it is not the device's, the mode when it is not full, in the order of
    their keys."""
    eff_d = signal_device(_effective_device(options or {}, device))
    named = []
    if options is not None and "bandgap_narrowing" in options:
        if eff_d.bandgap_narrowing != _raw_bgn_name(device):
            named.append(
                ("bandgap_narrowing", "null" if eff_d.bandgap_narrowing is None else eff_d.bandgap_narrowing)
            )
    if settings["irradiation_flux"] != nodes.canonical(float(eff_d.irradiation_flux)):
        named.append(("irradiation_flux", settings["irradiation_flux"]))
    if settings["mode"] != "full":
        named.append(("mode", settings["mode"]))
    named.append(("voltage", settings["voltage"]))
    named = sorted([*named, *settings.get("own", {}).items()], key=lambda item: item[0])
    return nodes.check_name(
        "_".join(
            f"{key}_{nodes.number_text(value)}"
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            else f"{key}_{value}"
            for key, value in named
        )
    )


def _view_matches(link: Path, points_file: Path, name: str, folder: Path, row: object) -> bool:
    try:
        if not folder.is_dir() or not link.is_symlink() or not points_file.is_file():
            return False
        if link.resolve() != folder.resolve():
            return False
        table = json.loads(points_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeError):
        return False
    return isinstance(table, dict) and table.get(name) == row


def _view(settings, device, folder, options=None):
    """field/points/<point> -> the node `folder`, and its row in field/points.json."""
    root = project_path("field")
    name = point_name(settings, device, options)
    values = {key: settings[key] for key in ("voltage", "irradiation_flux", "mode")}
    values.update(settings.get("own", {}))
    if options is not None and "bandgap_narrowing" in options:
        eff_bgn = signal_device(_effective_device(options, device)).bandgap_narrowing
        if eff_bgn != _raw_bgn_name(device):
            values["bandgap_narrowing"] = eff_bgn
    folder_path = Path(folder)
    row = nodes.canonical({"values": values, "node": folder_path.name})
    if _view_matches(root / "points" / name, root / "points.json", name, folder_path, row):
        return
    held = cast("IO[str] | None", nodes.lock(root / "points"))
    try:
        nodes.link(root / "points" / name, folder_path)
        table = json.loads((root / "points.json").read_text()) if (root / "points.json").is_file() else {}
        table[name] = row
        nodes.write_points(root, table)
    finally:
        if held is not None:
            held.close()


# What the solve of a field reads from its device, found in a process of its
# own: finding it empties the devices of devsim in the process it runs in.
_READ_OF = (
    "import json, sys\n"
    "from raser.core.field import solver_section\n"
    "json.dump(solver_section.read_of(json.load(sys.stdin)), sys.stdout)\n"
)


def _read_of(kwargs):
    """solver_section.read_of(kwargs), run in a process of its own: what the
    solve reads from the device, and the axes of its mesh."""
    import subprocess
    import sys

    given = {key: value for key, value in kwargs.items() if not callable(value)}
    done = subprocess.run(
        [sys.executable, "-c", _READ_OF],
        input=json.dumps(given, default=str),
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"what the field of {kwargs['det_name']} reads could not be found:\n{done.stderr}")
    return json.loads(done.stdout.strip().splitlines()[-1])


def _solve_kwargs(kwargs, cv, wf):
    """What the solver of the field is given: for the bias ramp, or for the weighting field."""
    return {
        **kwargs,
        "target": kwargs["det_name"],
        "bias": _bias(kwargs),
        "cv": cv,
        "wf": wf,
        "solver": _solver(kwargs),
        "_field_directory": kwargs["_run_path"],
    }


def _ramp_or_weighting(kwargs, cv, wf):
    """One solve into the folder of the node: the bias ramp, or the weighting field."""
    from raser.core.field import solver_section

    solver_section.main(_solve_kwargs(kwargs, cv, wf))


def _capacitance(kwargs):
    """The capacitance at one bias the field was saved at, the bias of the
    field itself when none is given, into the folder of that field as
    <bias>V.cv.json: the specific capacitance of the mesh, and beside it the
    area factor of the device that makes it the capacitance of the device."""
    # devsim stays out of the command line until a solve needs it.
    from raser.core.field import saved_point

    from raser.core.field.save_milestone import save_solved

    my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])
    voltage = _bias(kwargs) if kwargs["cv"] is None or kwargs["cv"] is True else float(kwargs["cv"])
    folder = Path(kwargs["_run_path"])
    value, frequency = saved_point.capacitance(
        my_d, folder, voltage, _solver(kwargs), threads=kwargs.get("threads")
    )
    point = {
        "voltage_V": voltage,
        "specific_capacitance_pF": value,
        "per": {1: "cm^2", 2: "cm", 3: "device"}[cast("int", my_d.dimension)],
        "area_factor": float(my_d.device_dict.get("area_factor", 1.0)),
        "frequency_Hz": frequency,
    }
    (folder / f"{voltage}V.cv.json").write_text(json.dumps(point, indent=2))
    save_solved(str(folder), "capacitance", voltage)
    print(point)


def _tcad_trapping(kwargs):
    """Validate and resolve the TCAD trapping rate import mode."""
    mode = kwargs.get("tcad_trapping")
    if mode is None:
        return "tdr"
    if kwargs.get("input") is None:
        raise ValueError("--tcad-trapping is only valid with -ext/--extract")
    if mode not in ("tdr", "lifetime"):
        raise ValueError(
            f"unsupported --tcad-trapping mode {mode!r}: choose 'tdr' or 'lifetime'"
        )
    return mode


def _import(kwargs):
    """The TCAD solution in the file of -ext, into the folder of the run as
    the field at the bias of that file."""
    from raser.core.field import tcad

    my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])
    bias = tcad.import_field(
        kwargs["input"],
        my_d,
        kwargs["_run_path"],
        kwargs["bias"],
        kwargs["flip"],
        trapping=_tcad_trapping(kwargs),
        threads=kwargs.get("threads"),
    )
    print(f"{kwargs['_run_path']}: the field of {kwargs['input']} at {bias} V")


def _complete_import(kwargs):
    """The weighting potentials and capacitances that the field imported from
    the file of -ext lacks, into its node: an import made before the
    capacitances were written has none."""
    from raser.core.field import tcad

    my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])
    bias = tcad.complete_weighting(
        kwargs["input"], my_d, kwargs["_run_path"], kwargs["bias"], kwargs["flip"],
        threads=kwargs.get("threads"),
    )
    print(f"{kwargs['_run_path']}: the weighting field of {kwargs['input']} at {bias} V")


def _empty_devsim():
    """devsim holds one device: emptied for the next part, with the linear
    solver it chose when it was loaded, which emptying forgets. With MKL that
    is the parameter direct_solver alone; with UMFPACK also solver_callback."""
    import devsim

    kept = {
        name: devsim.get_parameter(name=name)
        for name in ("direct_solver", "solver_callback")
        if name in devsim.get_parameter_list()
    }
    devsim.reset_devsim()
    for name, value in kept.items():
        devsim.set_parameter(name=name, value=value)


def solve(kwargs):
    """The field the command asks for, in its node: the node there is when
    one was solved under these settings for the device as it is, the parts
    it lacks solved into it; else a new node, named by these settings and
    what the solve reads, written as <node>.part and named when it is whole.
    A node that has its name is not written over: the sweep of a HEMT is
    whole when it is named, an imported field but for the weighting files an
    earlier import did not write, and the other parts are files of their own,
    listed in node.json when they are written.
    Then field/points links the point to it.

    --mode says how the field is found: "full" solves the electric field
    and the weighting field on the mesh of the device; "semi_fast" takes the
    electric field of a planar device and solves the weighting field of the
    fully depleted device; "fast" takes both from closed forms."""
    if kwargs["mode"] == "fast" and not HAS_DEVSIM:
        print(f"devsim is not installed: the field of {kwargs['det_name']} is found in the fast mode, not the full one")
    if kwargs["mode"] != "full":
        raise NotImplementedError(
            f"the {kwargs['mode']} mode of a field is not there yet: only field.mode 'full' is"
        )
    raw_device = kwargs["_files"]["device"]
    device = _effective_device(kwargs, raw_device)
    kwargs = {**kwargs, "_files": {**kwargs["_files"], "device": device}}
    asked = _settings(kwargs, device)
    folder = find(asked, device)
    inputs = None
    if folder is None:
        inputs = {"settings": asked, "read": _read_of(_solve_kwargs(kwargs, cv=False, wf=False))["read"]}
        folder = _nodes() / nodes.node_of(inputs)
    held = cast("IO[str] | None", nodes.lock(folder))
    try:
        if not (folder / "node.json").is_file():
            from raser.lifecycle.workflow import _commit

            part = nodes.start(folder, "field", inputs, {"code": _commit()}, held)
            _parts({**kwargs, "_run_path": str(part)})
            nodes.finish(part)
        else:
            _note_code_differs(folder)
            if kwargs["input"] is not None and not _weighting_written(folder, device, asked["voltage"]):
                _complete_import({**kwargs, "_run_path": str(folder)})
            elif kwargs["input"] is not None:
                print(f"{folder}: already solved")
            else:
                _parts({**kwargs, "_run_path": str(folder)})
    finally:
        if held is not None:
            held.close()
    _view(asked, raw_device, folder, kwargs)
    return None


def _parts(kwargs):
    """The parts that are named, in this order: -iv the field up to its bias
    with its IV, -cv the capacitance at one bias the field was saved at, -wf
    the weighting field of the read-out electrodes. With none named, the field
    with its IV and its CV along the ramp, then the weighting field, into the
    folder of the node, kwargs["_run_path"]. A part that its node.json lists
    as solved is left as it is. With -ext nothing is solved: the field is
    taken from a TCAD file."""
    if kwargs["input"] is not None:
        return _import(kwargs)
    if kwargs["umf"]:
        # Loading it makes UMFPACK the linear solver of devsim in this process,
        # where devsim would have taken MKL; without MKL devsim loads it itself.
        import devsim.umfpack.umfshim  # noqa: F401
    named = [
        part
        for part, asked in (
            ("iv", kwargs["iv"]),
            ("cv", kwargs["cv"] is not None),
            ("wf", kwargs["wf"]),
        )
        if asked
    ]
    cv_at = _bias(kwargs) if kwargs["cv"] is None or kwargs["cv"] is True else kwargs["cv"]
    have = {
        "iv": _solved(kwargs, "potential", _bias(kwargs)),
        "cv": _solved(kwargs, "capacitance", cv_at),
        "wf": _solved(kwargs, "weighting", _bias(kwargs))
        and _weighting_written(kwargs["_run_path"], kwargs["_files"]["device"], _bias(kwargs)),
    }
    left = [part for part in named or ["iv", "cv", "wf"] if not have[part]]
    for done, part in enumerate(left):
        if done:
            _empty_devsim()
        if part == "cv":
            _capacitance(kwargs)
        else:
            _ramp_or_weighting(kwargs, cv=not named, wf=part == "wf")
    if not left:
        print(f"{kwargs['_run_path']}: already solved")
    return None


def _solved_as(options, my_d):
    """The settings of a record as its solve takes them: the bias and the
    irradiation flux, those of the device where the record gives none, as
    a record written before the field settings were sections does not give
    the bias; the mode; the bandgap narrowing of the device with the
    record's override, so that an override left out and one of null are
    the same where the device has none; the field settings an experiment
    has of its own, none where the record gives none. Such a record gives
    them under their bare names. Each bias is a node of its own."""
    voltage, flux = options.get("voltage"), options.get("irradiation_flux")
    if voltage is None:
        voltage = my_d.voltage
    return {
        "voltage": None if voltage is None else float(voltage),
        "irradiation_flux": float(my_d.irradiation_flux if flux is None else flux),
        "mode": options.get("mode"),
        "bandgap_narrowing": my_d.bandgap_narrowing,
        "own": options.get("own") or {},
    }


def outdated(old, record):
    """What makes the field of an earlier solve out of date, or None: another
    flux, mode or bandgap narrowing as the solve takes them, other
    settings in the device file, or a change in what the solve read from the
    device."""
    options = flat(WORKFLOW, record["options"], "field")
    before_options = flat(WORKFLOW, old["options"], "field")
    try:
        before = signal_device(_effective_device(before_options, old["files"]["device"]))
        old_settings = _solved_as(before_options, before)
    except ValueError:
        return "the earlier run recorded an invalid device configuration"
    my_d = signal_device(_effective_device(options, record["files"]["device"]))
    now = _solved_as(options, my_d)
    if differing := [key for key in now if now[key] != old_settings[key]]:
        return "another " + ", ".join(differing)
    if my_d.device_dict.get("field") != before.device_dict.get("field"):
        return 'other settings under "field" in the device file'
    if "read" not in old:
        return None  # nothing was solved yet
    is_imported = record.get("settings", {}).get("imported") is not None
    if not is_imported and not _models_recorded(old["read"]):
        return "the field was solved before mobility_model or bandgap_narrowing was recorded"
    differing = changed(old["read"], my_d)
    return "the device has another " + ", ".join(differing) if differing else None


def job_command(kwargs):
    """The options of a field command that its run does not record."""
    trapping = _tcad_trapping(kwargs)
    words = [f"-{part}" for part in ("iv", "wf", "umf", "flip") if kwargs[part]]
    if kwargs["input"] is not None:
        words.append(f"-ext={os.path.abspath(kwargs['input'])}")
    if kwargs.get("tcad_trapping") is not None:
        words.append(f"--tcad-trapping={trapping}")
    if kwargs["cv"] is not None:
        words.append("-cv" if kwargs["cv"] is True else f"-cv={kwargs['cv']}")
    if kwargs["bias"] is not None:
        words.append(f"-bias={kwargs['bias']}")
    return words


def job_runtime_command(kwargs):
    """Run-resource options forwarded to field child jobs, kept out of shared folder hashes."""
    if (threads := kwargs.get("threads")) is not None:
        return ["--threads", str(threads)]
    return []


def settings(kwargs):
    """What of the command line of a field changes the field it solves: the
    linear solver -umf asks for, and the content of the TCAD file of -ext
    with the trapping mode and the direction of its coordinates. Other ones
    make the folder of the field out of date and solved anew.

    A TCAD import always records its trapping mode and whether its coordinates
    are flipped, so that a node imported under one mode or direction is not
    taken for one imported under another. A field solved by devsim records
    neither."""
    trapping = _tcad_trapping(kwargs)
    imported = None
    if kwargs.get("input") is not None:
        imported = hashlib.sha256(Path(kwargs["input"]).read_bytes()).hexdigest()
    result = {"umf": bool(kwargs.get("umf")), "imported": imported}
    if imported is not None:
        result["tcad_trapping"] = trapping
        result["flip"] = bool(kwargs.get("flip"))
    return result


def _one_bias_and_a_mode(options, files, left_out):
    """Before any job, a dry run too: the field of a point has a mode, and
    its bias is given once; field.device.bias.voltage is the bias that
    field.voltage gives, and two values of it would solve one of them."""
    if options.get("field.mode") is None:
        raise ValueError("config.json has no field.mode")
    inside = options.get("field.device.bias.voltage")
    if inside is not None and float(inside) != float(options["field.voltage"]):
        raise ValueError(
            f"field.voltage {options['field.voltage']:g} and field.device.bias.voltage {float(inside):g} "
            "are both the bias of the device: give it once, as field.voltage or -bias"
        )


WORKFLOW = Workflow(
    name="field",
    job=solve,
    command=job_command,
    runtime_command=job_runtime_command,
    keys=("field.voltage", "field.irradiation_flux", "field.mode", "field.bandgap_narrowing", "field.own"),
    optional=("field.bandgap_narrowing", "field.own"),
    # field.own: the field settings an experiment has of its own, as one
    # object, which only a field solved for its points is handed.
    internal=("field.own",),
    sections=("field",),
    scanned=("field",),
    slots={"field.device": "device"},
    in_file={"field.voltage": "device.bias.voltage"},
    validate=_one_bias_and_a_mode,
    seeds=False,
    outdated=outdated,
    settings=settings,
    # field/ of the project the command chose (project_of): its config, its
    # points and its nodes in one place, whatever folder the command runs in.
    folder=lambda kwargs: project_path("field"),
)


def _refuse_experiment_import(kwargs, folder, experiment=None):
    """An experiment folder entry solves the shared fields its config.json
    asks for; TCAD import and direct field options belong to the field of a
    device, not to it."""
    own_app = (
        experiment is not None
        and experiment.application
        and any(key.startswith("field.") for key in experiment.own_keys)
    )
    groups = (
        (
            [word for word, asked in (
                ("-ext", kwargs.get("input") is not None),
                ("--tcad-trapping", kwargs.get("tcad_trapping") is not None),
                ("-flip", bool(kwargs.get("flip"))),
            ) if asked],
            "import a TCAD field directly with `raser field <device> -ext=<file>`",
        ),
        (
            [word for word, asked in (
                ("-iv", kwargs.get("iv")),
                ("-cv", kwargs.get("cv") is not None),
                ("-wf", kwargs.get("wf")),
                ("-umf", kwargs.get("umf")),
                ("-bias", kwargs.get("bias") is not None),
                ("-irr", kwargs.get("irradiation_flux") is not None),
                ("--mode", kwargs.get("mode") is not None),
            ) if asked],
            "use `raser field <device>` for direct field options",
        ),
    )
    for given, fallback in groups:
        if given:
            advice = ""
            if experiment is not None:
                advice = f"; run `raser {experiment.name}` in {folder.resolve()}" if own_app else f"; {fallback}"
            raise ValueError(
                f"{folder}: an experiment folder entry solves the shared fields its config.json "
                f"asks for and does not take {' '.join(given)}{advice}"
            )


def _direct_settings(kwargs):
    """The direct options of `raser field <device>` as settings of its
    field section, over those of its config.json for this run: -bias is
    field.voltage, -irr field.irradiation_flux, --mode field.mode."""
    given = {
        address: kwargs[option]
        for option, address in (
            ("bias", "field.voltage"),
            ("irradiation_flux", "field.irradiation_flux"),
            ("mode", "field.mode"),
        )
        if kwargs.get(option) is not None
    }
    return {**kwargs, **given}


def project_of(target):
    """The project of `raser field <target>`, which holds its config.json,
    the device it reads, its nodes and its points. A target written as a
    path: that of supports.paths. A bare device name: the project
    RASER_PROJECT_PATH gives, when it is set; else the project of the field
    folder the command runs in when its config.json is the field of that
    device; else that of the
    name, work/<name>, examples/<name> or ./<name>, but work/<name> for an
    example without a field of its own: nothing is written into examples/."""
    if target is None:
        return paths.infer_project_root(None)
    if paths.is_path_input(target):
        return paths.infer_project_root(target)
    if os.environ.get("RASER_PROJECT_PATH"):
        return paths.project_root().resolve()
    here = Path.cwd()
    if here.name == "field" and (here / "config.json").is_file():
        config = json.loads((here / "config.json").read_text())
        if config.get("workflow") == WORKFLOW.name and config.get("device") == target:
            return here.parent
    project = paths.project_of(target)
    examples = paths.examples_root()
    if examples is not None and project.parent == examples and not (project / "field" / "config.json").is_file():
        return paths.work_root() / target
    return project


_DISALLOWED_DRAW_OPTIONS = (
    ("batch", "-b/--batch", bool),
    ("test", "-t/--test", bool),
    ("dry_run", "--dry-run", bool),
    ("mem", "-mem", lambda value: value is not None and value != 1),
    ("threads", "--threads", lambda value: value is not None),
    ("iv", "-iv", bool),
    ("cv", "-cv", lambda value: value is not None),
    ("wf", "-wf", bool),
    ("umf", "-umf", bool),
    ("bias", "-bias", lambda value: value is not None),
    ("irradiation_flux", "-irr/--irradiation_flux", lambda value: value is not None),
    ("mode", "--mode", lambda value: value is not None),
    ("input", "-ext/--extract", lambda value: value is not None),
    ("flip", "-flip", bool),
    ("tcad_trapping", "--tcad-trapping", lambda value: value is not None),
    ("generation", "--generation", lambda value: value is not None),
    ("run_id", "--run-id", lambda value: value is not None),
    ("job_dir", "--job-dir", lambda value: value is not None),
    ("job_index", "--job-index", lambda value: value is not None),
)


def run(kwargs):
    """raser field <device>: its field; raser field <experiment folder>: the
    fields the points of that experiment need, as its own command would
    solve them before its jobs start; raser field --draw <device>: the mesh
    of that device and the net doping on its nodes, without solving."""
    drawn = kwargs.get("draw")
    if drawn is not None:
        flags = [
            flag
            for key, flag, active in _DISALLOWED_DRAW_OPTIONS
            if active(kwargs.get(key))
        ]
        if flags:
            raise SystemExit(f"raser field --draw: does not support {', '.join(flags)}")
        if kwargs["det_name"] is not None:
            raise SystemExit(
                "raser field: give a device or an experiment folder, or --draw DEVICE, not both"
            )
        # devsim is imported only when a mesh is drawn.
        from raser.stages.field import draw as draw_module

        for path in draw_module.draw(drawn):
            print(f"raser: wrote {path}")
        return None
    if kwargs["det_name"] is None:
        if not (Path.cwd() / "config.json").is_file():
            raise SystemExit(
                "raser field: give a device or an experiment folder, or --draw DEVICE"
            )
        kwargs = {**kwargs, "det_name": "."}
    folder = paths.calling_folder() / Path(kwargs["det_name"]).expanduser()
    target = kwargs["det_name"]
    if paths.is_path_input(target) and not folder.exists():
        raise FileNotFoundError(f"{target}: no such file or directory")
    if not (folder / "config.json").is_file():
        _tcad_trapping(kwargs)
        if not kwargs.get("job_dir"):
            device = device_json(target)
            if "direct_edep" in device:
                signal_device(device, target)
            if not paths.is_path_input(target):
                # A device by its name: a field without a config.json gets one.
                kwargs["_first_settings"] = FIRST_SETTINGS
            if kwargs.get("input") is not None:
                # One TCAD file is one bias, that of the file on the electrode
                # the device is biased on, as config.json may set it: the run
                # has that bias alone, whatever field.voltage would scan.
                from raser.core.field import tcad

                written = read_config(WORKFLOW, project_path("field")).get("set", {})
                electrode = written.get("field.device.bias.electrode") or device["bias"]["electrode"]
                bias = tcad.bias_of(kwargs["input"], electrode, kwargs["bias"])
                kwargs = {**kwargs, "bias": bias}
        return execute(WORKFLOW, _direct_settings(kwargs))
    config = json.loads((folder / "config.json").read_text())
    words = config["workflow"].split()
    if not words:
        raise KeyError(config["workflow"])
    if words == WORKFLOW.words:
        device = config.get("device")
        if not isinstance(device, str) or not device.strip():
            raise ValueError(f"{folder}/config.json: field has no valid device")
        raise SystemExit(f"{folder}: this is the field itself; give its device, raser field {device}")
    _refuse_experiment_import(kwargs, folder, WORKFLOWS.get(config["workflow"]))
    experiment = WORKFLOWS[config["workflow"]]
    # The stages this command runs: those the experiment's config.json chooses.
    settings = read_config(experiment, folder)
    experiment = of_run(experiment, settings.get("set", {}))
    folder = folder.resolve()
    with project_root_context(active_project_root(experiment, folder, kwargs), kwargs["_components_of"][words[0]]):
        make_shared(
            experiment,
            {**kwargs, "det_name": config.get("device"), "_application": experiment.application},
            folder,
        )
    return None


def _flux_of_run(my_d, options):
    """The flux of the field a command or a run of the chain takes: its
    option, else that of the device. A flux needs the irradiation model of
    the device: without one the field would be solved as not irradiated."""
    asked = options.get("irradiation_flux")
    flux = float(asked if asked is not None else my_d.irradiation_flux)
    if flux != 0 and my_d.irradiation_model is None:
        raise ValueError(
            f"{my_d.det_name} has no irradiation_model: its field cannot be solved at the irradiation flux {flux:g}"
        )
    return flux


def ready(options, files, iv_only=False):
    """The node of the field a point of the chain takes, or None when
    `raser field` has to solve it: there is none under its settings for the
    device as it is, or the one there is has no field at the bias of the
    point, or, unless the point takes the field and its IV alone (`iv_only`),
    not the weighting field and the capacitances of every electrode."""
    device = _effective_device(options, files["device"])
    asked = _settings(options, device)
    folder = find(asked, device)
    if folder is None:
        return None
    solved = nodes.read(folder).get("solved", {})
    bias = float(asked["voltage"])
    if bias not in solved.get("potential", []):
        return None
    if iv_only:
        return folder
    if bias not in solved.get("weighting", []):
        return None
    return folder if _weighting_written(folder, device, bias) else None


def folder_of(kwargs):
    """The node of the field a slice of the chain drifts in or reads its
    circuit from; an error when it is not there, as the command of the chain
    solves it before its jobs start. Its mode is field.mode: the bare "mode"
    a slice other than the field sees is trigger.mode."""
    if "_field_node" in kwargs:
        expected = kwargs["_field_node"]
        name = kwargs["_files"]["device"]["det_name"]
        if expected is None:
            raise FileNotFoundError(
                f"no field of {name} was recorded for this run: solve it and run the command again"
            )
        folder = ready({**kwargs, "mode": kwargs["field.mode"]}, kwargs["_files"])
        if folder is None or folder.name != expected:
            found = None if folder is None else folder.name
            raise FileNotFoundError(
                f"the recorded field {expected} of {name} does not match the ready field {found!r}"
            )
        return folder
    folder = ready({**kwargs, "mode": kwargs["field.mode"]}, kwargs["_files"])
    if folder is None:
        name = kwargs["_files"]["device"]["det_name"]
        raise FileNotFoundError(f"no field of {name} ready for this run: solve it with `raser field {name}`")
    return folder


def stamp(options, files, iv_only=False):
    """What tells one field a point takes from another: its node, or None
    when it is not ready."""
    folder = ready(options, files, iv_only)
    return None if folder is None else folder.name


def snapshot(options, files, iv_only=False):
    """The node of the field a point takes and its stamp, from one look at the
    nodes: a stamp and a link made from two looks may be of two nodes."""
    folder = ready(options, files, iv_only)
    return folder, (None if folder is None else folder.name)


def view(options, files, iv_only=False, folder=None):
    """field/points for the field a point takes, when it is ready: a field
    that is reused gets the link and the row that solving it gives. While
    another command writes field/points, or when field/points cannot be written,
    this one says so and goes on. `folder` is the node the caller has taken the
    point to read; without it the node is looked for."""
    if folder is None:
        folder = ready(options, files, iv_only)
    if folder is None:
        return
    _note_code_differs(folder, once=True)
    settings = _settings(options, _effective_device(options, files["device"]))
    try:
        _view(settings, files["device"], folder, options)
    except nodes.Running as running:
        print(f"note: the view of {folder} is not updated: {running}")
    except OSError as error:
        if not isinstance(error, PermissionError) and error.errno not in (errno.EACCES, errno.EROFS):
            raise
        print(f"note: the view of {folder} is not updated: {error}")


def start(kwargs, options, files, iv_only=False):
    """`raser field <device> -bias <bias of the point>` for a field that is
    not ready, of the device file of the point, at the flux of the point;
    its run in a folder of its own, named by all its job reads; as jobs on
    the cluster when the command has -b. With `iv_only` the field and its IV
    alone, -iv; the field settings the experiment has of its own,
    options["own"], are handed as one object, field.own."""
    device = _effective_device(options, files["device"])
    my_d = signal_device(device)
    if options.get("mode") is None:
        raise ValueError("config.json has no field.mode")
    # Every setting of the field is given, and the device whole as this
    # point resolved it: the field's own config.json gives none of them.
    words = ["field", device["det_name"], "-bias", str(my_d.voltage), "--mode", options["mode"]]
    if iv_only:
        words.append("-iv")
    if (threads := kwargs.get("threads")) is not None:
        words.extend(["--threads", str(threads)])
    parser = argparse.ArgumentParser(prog="raser")
    register(parser.add_subparsers(dest="_command"))
    field_kwargs = _direct_settings(vars(parser.parse_args(words)))
    flux = _flux_of_run(my_d, options)
    other_flux = flux != float(my_d.irradiation_flux)
    overlay: dict[str, dict] = {
        "set": {"field.irradiation_flux": flux if other_flux else None},
        "files": {"device": device},
    }
    own = options.get("own") or {}
    if own:
        overlay["set"]["field.own"] = own
    # jobs=1: each field is solved in a process of its own, as devsim holds
    # one device a process, and the command of the experiment never loads it.
    field_kwargs.update(
        batch=kwargs["batch"],
        mem=kwargs["mem"],
        jobs=1,
        _argv=None if other_flux or own else words,
        _entry_command_prefix=("field",),
        overlay=overlay,
        # the config.json of the field, where there is none: that of `raser field <device>`
        _first_settings=FIRST_SETTINGS,
        # the command of the experiment, which the field job starts again when it is done
        _waiting=kwargs.get("_waiting"),
    )
    extra = ", ".join(
        [*([f"field.irradiation_flux={flux!r}"] if other_flux else []), *(f"{key}={value!r}" for key, value in own.items())]
    )
    print("solving the field first: " + " ".join(["raser", *words]) + (f" ({extra})" if extra else ""))
    # The point is this experiment's, not one of the field's own scans.
    execute(WORKFLOW, field_kwargs, register=False)


def shared(own=(), iv_only=False):
    """The field the points of an experiment take, shared by the experiments
    of its device: `own` the bare names of the field settings only that
    experiment has, which go into the settings of the node; `iv_only` when
    it takes the field and its IV alone, without the weighting field."""

    def mine(options):
        return {**options, "own": {key: options[key] for key in own}}

    return Shared(
        ready=lambda options, files: ready(mine(options), files, iv_only),
        start=lambda kwargs, options, files: start(kwargs, mine(options), files, iv_only),
        stamp=lambda options, files: stamp(mine(options), files, iv_only),
        view=lambda options, files: view(mine(options), files, iv_only),
        snapshot_of=lambda options, files: snapshot(mine(options), files, iv_only),
        view_at_of=lambda options, files, folder: view(mine(options), files, iv_only, folder),
    )


SHARED = shared()


def _parse_threads(text: str) -> int:
    try:
        threads = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer") from None
    if threads < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return threads


def register(subparsers):
    parser = subparsers.add_parser(
        "field", aliases=["fld"], help="stage: the fields of a device, its weighting fields and IV/CV"
    )
    parser.add_argument(
        "det_name",
        nargs="?",
        help="a device, or an experiment folder whose points' fields to solve",
    )
    parser.add_argument(
        "--draw",
        metavar="DEVICE",
        help="draw the mesh of DEVICE and the net doping on its nodes into "
        "work/<device>/plots/ (mesh.png, mesh_doping.png), and solve nothing",
    )
    parser.add_argument("-iv", help="the field and its IV", action="store_true")
    parser.add_argument(
        "-cv",
        metavar="V",
        type=float,
        nargs="?",
        const=True,
        help="the capacitance at one saved bias, the bias of the field by default",
    )
    parser.add_argument("-wf", help="the weighting field", action="store_true")
    parser.add_argument(
        "-irr", "--irradiation_flux", help="irradiationm flux", type=float
    )
    parser.add_argument(
        "--mode",
        choices=("full", "semi_fast", "fast"),
        help="how the field is found: solved in full, the planar field with a solved weighting field, or closed forms; "
        "that of the field's config.json when not given",
    )
    parser.add_argument(
        "--threads",
        metavar="N",
        type=_parse_threads,
        help="DEVSIM assembly threads (default: up to four, shared among local jobs)",
    )
    parser.add_argument("-bias", help="bias voltage", type=float)
    parser.add_argument("-umf", help="use umf solver", action="store_true")
    parser.add_argument(
        "-ext",
        "--extract",
        dest="input",
        metavar="TCAD_FILE",
        help="import a TCAD field file",
    )
    parser.add_argument(
        "-flip", help="flip the direction of the electric field", action="store_true"
    )
    parser.add_argument(
        "--tcad-trapping",
        dest="tcad_trapping",
        choices=("tdr", "lifetime"),
        default=None,
        help="how a TCAD import (-ext) reads trapping rates: 'tdr' (default, custom "
        "TrappingRate_n/p in s^-1) or 'lifetime' (1 / eLifetime and 1 / hLifetime in s)",
    )
    WORKFLOW.attach(parser)
    parser.set_defaults(_run=lambda kwargs: run(kwargs), _project="det_name", _project_of=project_of)
