"""The field stage: the fields of a device, in ./<device>/field of the current folder.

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
import math
import os
import secrets
import shutil
import sys
import tempfile
from contextlib import AbstractContextManager
from contextlib import contextmanager
from contextlib import nullcontext
from contextvars import ContextVar
from pathlib import Path
from sys import float_info
from typing import IO
from typing import cast

from raser.core.device.build_device import Detector
from raser.core.device.build_device import SOLVER
from raser.core.device.build_device import device_file
from raser.core.device.build_device import device_json
from raser.core.device.build_device import silicon_lifetimes
from raser.core.device.build_device import validate_device_keys
from raser.core.device.geometry import mesh_axes
from raser.core.device.geometry import section_solve_device
from raser.core.device.geometry import shared_central_section_name
from raser.core.field.assets import bias_file_name
from raser.core.field.assets import field_pickle_path
from raser.core.field.assets import weighting_contacts
from raser.core.field import gmsh_mesh
from raser.core.field.gmsh_mesh.validator import validate_msh
from raser.core.field.reading import changed, models_recorded
from raser.core.field.solved import HAS_DEVSIM
from raser.core.field.solved import record_of
from raser.core.field.solved import validate_tcad_trapping_mode
from raser.lifecycle import nodes
from raser.lifecycle.slices import Shared
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import Workflow
from raser.lifecycle.workflow import active_project_root
from raser.lifecycle.workflow import device_file_of_run
from raser.lifecycle.workflow import execute
from raser.lifecycle.workflow import flat
from raser.lifecycle.workflow import make_shared
from raser.lifecycle.workflow import of_run
from raser.lifecycle.workflow import read_config
from raser.supports import paths
from raser.supports.components import component_directory
from raser.supports.components import load_component
from raser.supports.paths import project_path
from raser.supports.paths import project_root_context

# The settings of the field a first `raser field <device>` writes into its
# config.json, those of the built-in templates: solved in full, at the flux of the device.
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


def signal_device(device: dict, device_name: str | Path | None = None, files=None) -> Detector:
    """Build a device for field solving, induced current, or readout; `files`
    the files it names made ready for this run, as Detector takes them."""
    my_d = Detector(device["det_name"] if device_name is None else device_name, device, files)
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


def _stopped(folder, bias):
    """Why the node `folder` has no field at `bias` and none is to be solved:
    its ramp ended at the current limit before it. None when it did not."""
    stop = record_of(folder).get("stopped")
    if stop is None or abs(bias) <= abs(stop["voltage_V"]):
        return None
    return (
        f"the ramp stopped at {stop['voltage_V']} V, where the current {stop['current_A']:.3g} A "
        f"reaches field.solver.current_limit = {stop['limit_A']:g} A: there is no field at {float(bias)} V, "
        f"the curve is in {Path(folder) / 'iv.csv'}"
    )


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


def read_mesh(selector):
    """Read the 1D spacing table without changing the recorded selector."""
    if not isinstance(selector, str) or not selector.strip():
        raise ValueError("field.mesh needs a component name or a JSON file path")
    try:
        return load_component("mesh", selector)[1]
    except (TypeError, ValueError) as error:
        raise ValueError(f"field.mesh needs a JSON object: {error}") from error


def _selected_device(options, files):
    """Only the field reads the selected spacings. Keep the deposit device intact."""
    device = _effective_device(options, files["device"])
    if options.get("field.mesh") is None:
        return device
    detector = signal_device(device)
    lines = device.get("mesh", {}).get("1D_mesh", {}).get("mesh_line")
    if detector.dimension != 1 or detector.mesher == "sde" or not lines:
        raise ValueError(f"field.mesh requires a 1D DEVSIM mesh on {detector.det_name}")
    mesh = files.get("mesh")
    if not isinstance(mesh, dict) or set(mesh) != {"ps"} or not isinstance(mesh["ps"], dict):
        raise ValueError("field.mesh must contain only a ps object of 1D spacings [cm]")
    ps = mesh["ps"]
    if len(ps) != len(lines) or ps.keys() != {line.get("tag") for line in lines}:
        raise ValueError("field.mesh needs exactly one ps for each 1D mesh_line tag")
    selected = copy.deepcopy(device)
    for line in selected["mesh"]["1D_mesh"]["mesh_line"]:
        value = ps[line["tag"]]
        if type(value) not in (int, float) or not 0 < value <= float_info.max:
            raise ValueError(f"field.mesh needs a positive finite ps [cm] for {line['tag']}")
        line["ps"] = value
    return selected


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


def _nodes(device=None):
    section_name = shared_central_section_name(device) if isinstance(device, dict) else None
    if section_name is not None:
        det_name = str(device.get("det_name", ""))
        if det_name and paths.project_root().resolve() == paths.project_of(det_name).resolve():
            return paths.project_of(section_name) / "field" / "nodes"
    return project_path("field", "nodes")


_LOOKUP_CACHE: ContextVar[dict[Path, dict[str, list[tuple[Path, dict]]]] | None] = ContextVar(
    "raser_field_lookup_cache", default=None
)


@contextmanager
def lookup_cache():
    """Index field/nodes/*/node.json by settings once for a planning pass."""
    token = _LOOKUP_CACHE.set({})
    try:
        yield
    finally:
        _LOOKUP_CACHE.reset(token)


def _candidates_for(settings, device=None):
    cache = _LOOKUP_CACHE.get()
    nodes_dir = _nodes(device)
    if cache is None:
        for path in sorted(nodes_dir.glob("*/node.json")):
            if path.parent.name.endswith(".part"):
                continue  # still written, whatever its state says
            record = nodes.read(path.parent)
            inputs = record.get("inputs")
            if record.get("state") == "done" and isinstance(inputs, dict) and inputs.get("settings") == settings:
                yield path.parent, record
        return
    key_dir = nodes_dir.resolve()
    index = cache.get(key_dir)
    if index is None:
        index = {}
        for path in sorted(nodes_dir.glob("*/node.json")):
            if path.parent.name.endswith(".part"):
                continue  # still written, whatever its state says
            record = nodes.read(path.parent)
            inputs = record.get("inputs")
            if record.get("state") != "done" or not isinstance(inputs, dict) or "settings" not in inputs:
                continue
            settings_key = json.dumps(inputs["settings"], sort_keys=True)
            index.setdefault(settings_key, []).append((path.parent, record))
        cache[key_dir] = index
    yield from index.get(json.dumps(settings, sort_keys=True), ())


def _solve_device(device, asked=None):
    """Canonical section device when `device` shares a translation-invariant central section."""
    if shared_central_section_name(device) is None:
        return device
    voltage = None if asked is None else asked.get("voltage")
    flux = None if asked is None else asked.get("irradiation_flux")
    return section_solve_device(device, voltage=voltage, irradiation_flux=flux)


def _gmsh_file(my_d):
    """mesh.gmsh_mesh.file when a solve of `my_d` builds its mesh from a Gmsh
    file, in two or three dimensions; None for any other mesh."""
    mesh = my_d.device_dict.get("mesh")
    if not isinstance(mesh, dict) or not mesh.get("gmsh_mesh") or my_d.dimension not in (2, 3):
        return None
    return mesh["gmsh_mesh"].get("file")


def _mesh_source(my_d, tell=False):
    """Where the Gmsh mesh of `my_d` comes from, the first that holds:
    ("external", name, path) for a name written with a folder in it, "./"
    among them, relative to the device json, or a file of that name in
    components/device/ of the project; ("generated", name, None) for a name a
    generator is registered under, the mesh of which is the one the device
    solves on; else ("external", name, path) where Detector.file finds it.
    None for a device whose solve builds no Gmsh mesh. With `tell`, a
    registered name the project gives a file of is said once."""
    name = _gmsh_file(my_d)
    if name is None:
        return None
    if os.path.dirname(name):  # as written: Path("./a.msh") is Path("a.msh")
        path = Path(name).expanduser()
        if not path.is_absolute():
            path = Path(my_d.definition_path).parent / path
        path = path.resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Cannot find {path}, named by {my_d.definition_path}")
        return "external", name, path
    own = project_path("components", "device", name)
    if own.is_file():
        if tell and gmsh_mesh.is_registered(name):
            print(f"note: {own} is the mesh of {my_d.det_name}: no mesh is made from its geometry")
        return "external", name, own.resolve()
    if gmsh_mesh.is_registered(name):
        generator = gmsh_mesh.registered_generator(name)
        made = (generator.dimension, generator.axes, generator.plugin)
        solved = (my_d.dimension, mesh_axes(my_d), my_d.is_plugin())
        if made != solved:
            raise ValueError(
                f"{my_d.definition_path}: the mesh {name} is made in {made[0]} dimensions, axes {made[1]}, "
                f"plugin {made[2]}; the field of {my_d.det_name} is solved in {solved[0]} dimensions, "
                f"axes {solved[1]}, plugin {solved[2]}"
            )
        return "generated", name, None
    return "external", name, my_d.file(name)


def _published(folder, inputs, name):
    """The sha256 of the mesh `name` published in `folder` for `inputs`,
    None when there is none; an error when the folder is there but is not
    that mesh whole. Parts being written beside it are not looked at."""
    # The folder is named whole, with its node.json in it: a folder that is
    # there is looked into, one that is not has none.
    if not folder.exists():
        return None
    if not (folder / "node.json").is_file():
        raise RuntimeError(f"{folder} has no node.json, it is not a whole mesh: remove it and run again")
    record = nodes.found(folder, inputs)  # another fingerprint of the same name is an error
    assert record is not None
    notes = record.get("notes", {})
    digest = notes.get("sha256")
    if record.get("state") != "done" or not (folder / name).is_file() or nodes.file_digest(folder / name) != digest:
        raise RuntimeError(f"{folder / name} is not the mesh its node.json records: remove {folder} and run again")
    if notes.get("plot"):
        missing_plots = [
            f"plots/mesh{ext}"
            for ext in (".png", ".pdf")
            if not (folder / "plots" / f"mesh{ext}").is_file()
        ]
        if missing_plots:
            raise RuntimeError(
                f"{folder} is missing recorded mesh plot(s) {', '.join(missing_plots)}: "
                f"remove {folder} and run again"
            )
    return digest


def _draw_gmsh_mesh(msh_path, plots_dir, my_d):
    """Draw pure Gmsh mesh `plots/mesh.png` (no doping) for a published mesh asset."""
    from raser.core.field import mesh_draw

    return mesh_draw.draw_msh(msh_path, plots_dir, my_d)


def _ensure_legacy_mesh_plot(folder, inputs, name, my_d):
    """Backfill `plots/mesh.{png,pdf}` under the node lock for a legacy Gmsh
    cache written before `notes.plot` existed."""
    plots_dir = folder / "plots"
    for target in (
        folder,
        plots_dir,
        plots_dir / "mesh.png",
        plots_dir / "mesh.pdf",
        folder / "node.json",
    ):
        paths.refuse_in_templates(target)
    held = cast("IO[str] | None", nodes.lock(folder, wait=True))
    try:
        _published(folder, inputs, name)
        record = nodes.read(folder)
        notes = record.get("notes") or {}
        if notes.get("plot"):
            return
        for target in (
            plots_dir,
            plots_dir / "mesh.png",
            plots_dir / "mesh.pdf",
            folder / "node.json",
        ):
            paths.refuse_in_templates(target)
        tmp_dir = folder / f".plots.{os.getpid()}_{secrets.token_hex(4)}.part"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            _draw_gmsh_mesh(folder / name, tmp_dir, my_d)
            plots_dir.mkdir(exist_ok=True)
            for ext in (".png", ".pdf"):
                os.replace(tmp_dir / f"mesh{ext}", plots_dir / f"mesh{ext}")
            updated = dict(record)
            updated["notes"] = {**notes, "plot": "plots/mesh.png"}
            tmp_json = folder / f".node.{os.getpid()}_{secrets.token_hex(4)}.json"
            tmp_json.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_json, folder / "node.json")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        _published(folder, inputs, name)
    finally:
        if held is not None:
            held.close()


def _publish(folder, inputs, name, my_d):
    """Make the mesh `name` of `my_d` into `folder` and return its sha256:
    under the lock of the folder, in a part of this process's own, named
    when it is whole and checked; the one another process published first
    when it did."""
    held = cast("IO[str] | None", nodes.lock(folder, wait=True))
    try:
        digest = _published(folder, inputs, name)
        if digest is None:
            from raser.lifecycle.workflow import _commit

            part = nodes.start(folder, "field", inputs, {"code": _commit()})
            try:
                made = gmsh_mesh.generate_mesh(name, my_d.device_dict, part / name)
                _draw_gmsh_mesh(part / name, part / "plots", my_d)
            except BaseException:
                shutil.rmtree(part, ignore_errors=True)
                raise
            notes = {
                "file": name,
                "sha256": nodes.file_digest(part / name),
                "bytes": (part / name).stat().st_size,
                "plot": "plots/mesh.png",
                **made,
            }
            nodes.finish(part, notes=notes)
            digest = _published(folder, inputs, name)
            if digest is None:
                raise RuntimeError(f"{folder}: the mesh made is not there")
            print(
                f"made the mesh {name} of {my_d.det_name} into {folder}: "
                f"{made['nodes']} nodes, {made['elements']} elements, {made['elapsed_s']:.2f} s"
            )
        return digest
    finally:
        if held is not None:
            held.close()


def _generated(my_d, name, make):
    """The mesh `name` a generator makes of `my_d`, in field/mesh/<M>/ of the
    project, as Detector takes the files it names; with `make` it is made
    when it is not there, else None says it is not."""
    inputs = gmsh_mesh.mesh_fingerprint_inputs(name, my_d.device_dict)
    folder = project_path("field", "mesh", nodes.node_of(inputs))
    digest = _published(folder, inputs, name)
    if digest is None:
        if not make:
            return None
        digest = _publish(folder, inputs, name, my_d)
    elif make and not (nodes.read(folder).get("notes") or {}).get("plot"):
        _ensure_legacy_mesh_plot(folder, inputs, name, my_d)
    return {
        name: {
            "path": str(folder / name),
            "sha256": digest,
            "source": "generated",
            "fingerprint": nodes.fingerprint(inputs),
        }
    }


def _gmsh_files(my_d):
    """The Gmsh mesh of `my_d` as it is now, looked for and not made, as
    Detector takes the files it names: {name: {"path", "sha256", "source"},
    with "fingerprint" for a mesh made here}; {} for a device whose solve
    builds no Gmsh mesh; None for a mesh a generator makes that is not made."""
    source = _mesh_source(my_d)
    if source is None:
        return {}
    kind, name, path = source
    if kind == "generated":
        return _generated(my_d, name, make=False)
    return {
        name: {
            "path": str(path),
            "sha256": nodes.file_digest(path),
            "source": "external",
        }
    }


@contextmanager
def ensure_gmsh_mesh(my_d):
    """The Gmsh mesh a solve or a drawing of `my_d` reads, while it reads
    it, as _gmsh_files gives it: one a generator makes is made when it is
    not made yet; an external one is read once, its sha256 D taken of those
    bytes, into a temporary folder of this run's own, checked there and
    removed with it when the run is done."""
    source = _mesh_source(my_d, tell=True)
    if source is None:
        yield {}
        return
    kind, name, path = source
    if kind == "generated":
        yield _generated(my_d, name, make=True)
        return
    with tempfile.TemporaryDirectory(prefix="raser-mesh-") as private:
        data = Path(path).read_bytes()
        copy_of = Path(private) / Path(path).name
        copy_of.write_bytes(data)
        validate_msh(copy_of, my_d.device_dict["mesh"]["gmsh_mesh"], my_d.dimension)
        yield {
            name: {
                "path": str(copy_of),
                "sha256": hashlib.sha256(data).hexdigest(),
                "source": "external",
            }
        }


@contextmanager
def _ready_mesh(my_d):
    """ensure_gmsh_mesh of `my_d`, which has to hold the Gmsh mesh the device
    names: a mesh it does not hold is never looked for beside the json."""
    with ensure_gmsh_mesh(my_d) as files:
        name = _gmsh_file(my_d)
        if name is not None and name not in files:
            raise RuntimeError(
                f"the Gmsh mesh {name} of {my_d.definition_path} was not made ready for this run: nothing is read"
            )
        yield files


def _mesh_identity(files):
    """What a field node records of its Gmsh mesh: where it comes from, and
    the fingerprint of a mesh made here; None for no Gmsh mesh. The content,
    its sha256, the node records as a file it read."""
    for entry in files.values():
        return {key: entry[key] for key in ("source", "fingerprint") if key in entry}
    return None


def _of_mesh(record, files):
    """Whether the field node of node.json `record` is of the Gmsh mesh
    `files`: its inputs.mesh is the identity of that mesh, and what its solve
    read has the sha256 of every file of it."""
    inputs = record["inputs"]
    read = inputs.get("read", {}).get("files", {})
    return inputs.get("mesh") == _mesh_identity(files) and all(
        read.get(name) == "sha256:" + entry["sha256"] for name, entry in files.items()
    )


def _not_reusable(folder, record, settings, files):
    """Why the node `folder` with node.json `record` is not the field asked
    for with `settings` on the Gmsh mesh `files`, None when it is: it is
    done, asked with these settings, named by and holding the fingerprint
    of the inputs it records, and of this mesh. find and solve, once it
    holds the lock of a node, ask the same."""
    inputs = record.get("inputs")
    if not isinstance(inputs, dict):
        return "records no inputs"
    if record.get("stage") != "field" or record.get("node") != Path(folder).name:
        return "is not recorded as the field node of its folder"
    if record.get("state") != "done":
        return "is not done"
    if inputs.get("settings") != settings:
        return "was not asked with the settings of this solve"
    # A Gmsh field solved before its node recorded its mesh does not say which it was.
    if not _of_mesh(record, files):
        return "does not record the mesh it is solved for now"
    if record.get("fingerprint") != nodes.fingerprint(inputs) or Path(folder).name != nodes.node_of(inputs):
        return "does not have the fingerprint of the inputs it records"
    return None


def find(settings, device, files=None, device_name=None):
    """The node of the field of `device` under these settings: a node that
    has its name, asked with them and with the Gmsh mesh `files` gives,
    whose recorded reading the device still gives, as `changed` compares
    it. None when there is none. Without `files` the mesh is looked for and
    not made: a mesh a generator makes that is not made yet has no field.
    `device_name` the name or the path of the json of the device, as
    Detector takes it: the files it names are found beside that json."""
    solve_device = _solve_device(device, settings)
    if device_name is None:
        device_name = device["det_name"]
    if files is None:
        files = (
            {}
            if settings["imported"] is not None
            else _gmsh_files(signal_device(solve_device, device_name))
        )
        if files is None:
            return None
    my_d = signal_device(solve_device, device_name, files=files)
    for folder, record in _candidates_for(settings, device):
        if _not_reusable(folder, record, settings, files) is not None:
            continue
        read = record["inputs"]["read"]
        # A node solved before a solve noted the solver settings of the device,
        # "field" in its file, does not say which it was solved with.
        if settings["imported"] is None and "field" not in read["keys"]:
            continue
        if settings["imported"] is None and not models_recorded(read, my_d):
            continue
        if (
            settings["imported"] is None
            and "defect" in device
            and "defect" not in read["keys"]
        ):
            continue
        if not changed(read, my_d):
            return folder
    return None


def _raw_bgn_name(device):
    """Bandgap narrowing label implied by the raw device dict without full validation."""
    if "bandgap_narrowing" in device:
        return device["bandgap_narrowing"]
    if (device.get("defect") or {}).get("irradiation_model") == "Schwandt":
        return "Slotboom"
    return None


def point_name(settings, device, options=None):
    """The name of the point of the field under these settings: the bias
    and the field settings the experiment has of its own always, the
    bandgap narrowing when overridden away from the device's, the flux when
    it is not the device's, the mode when it is not full, in the order of
    their keys."""
    eff_d = signal_device(_effective_device(options or {}, device))
    named: list[tuple[str, object]] = []
    if device.get("material") == "Si" and settings.get("imported") is None and (
        eff_d.device_dict.get("srh_lifetime") or eff_d.device_dict.get("parameter", {}).get("name") in ("taun", "taup")
    ):
        named.extend(silicon_lifetimes(eff_d.device_dict).items())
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
    if options and "field.mesh_id" in options:
        named.insert(0, ("mesh", options["field.mesh_id"]))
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


def _view(settings, device, folder, options=None, *, wait: bool = False):
    """field/points/<point> -> the node `folder`, and its row in field/points.json."""
    root = project_path("field")
    name = point_name(settings, device, options)
    values = {key: settings[key] for key in ("voltage", "irradiation_flux", "mode")}
    values.update(settings.get("own", {}))
    if device.get("material") == "Si" and settings.get("imported") is None:
        values["srh_lifetime"] = silicon_lifetimes(device)
    if options and "field.mesh_id" in options:
        values["mesh_id"] = options["field.mesh_id"]
    if options is not None and "bandgap_narrowing" in options:
        eff_bgn = signal_device(_effective_device(options, device)).bandgap_narrowing
        if eff_bgn != _raw_bgn_name(device):
            values["bandgap_narrowing"] = eff_bgn
    folder_path = Path(folder)
    row = nodes.canonical({"values": values, "node": folder_path.name})
    if _view_matches(root / "points" / name, root / "points.json", name, folder_path, row):
        return
    held = cast("IO[str] | None", nodes.lock(root / "points", wait=wait))
    if held is None:
        raise OSError(
            errno.ENOLCK,
            f"{root / 'points'}: cannot lock the shared field views here; solved field stays at {folder_path}",
        )
    try:
        if _view_matches(root / "points" / name, root / "points.json", name, folder_path, row):
            return
        nodes.link(root / "points" / name, folder_path)
        table = json.loads((root / "points.json").read_text()) if (root / "points.json").is_file() else {}
        table[name] = row
        nodes.write_points(root, table)
    finally:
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

    try:
        solver_section.main(_solve_kwargs(kwargs, cv, wf))
    finally:
        if "devsim" in sys.modules:
            _empty_devsim()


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
    try:
        value, frequency = saved_point.capacitance(
            my_d, folder, voltage, _solver(kwargs), threads=kwargs.get("threads")
        )
    finally:
        if "devsim" in sys.modules:
            _empty_devsim()
    point = {
        "voltage_V": voltage,
        "specific_capacitance_pF": value,
        "per": {1: "cm^2", 2: "cm", 3: "device"}[cast("int", my_d.dimension)],
        "area_factor": float(my_d.device_dict.get("area_factor", 1.0)),
        "frequency_Hz": frequency,
    }
    (folder / bias_file_name(voltage, ".cv.json")).write_text(json.dumps(point, indent=2))
    save_solved(str(folder), "capacitance", voltage)
    print(point)


def _tcad_trapping(kwargs):
    """Validate and resolve the TCAD trapping rate import mode."""
    mode = kwargs.get("tcad_trapping")
    if mode is None:
        return "tdr"
    if kwargs.get("input") is None:
        raise ValueError("--tcad-trapping is only valid with -ext/--extract")
    return validate_tcad_trapping_mode(mode, option="--tcad-trapping")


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
    asked = _settings(kwargs, device)
    solve_device = _solve_device(device, asked)
    meshed: AbstractContextManager[dict] = (
        nullcontext({})
        if kwargs["input"] is not None
        else _ready_mesh(signal_device(solve_device, kwargs["det_name"]))
    )
    with meshed as files:
        folder = _solve_into(kwargs, device, asked, files)
    _view(asked, raw_device, folder, kwargs, wait=True)
    if (why := _stopped(folder, asked["voltage"])) is not None:
        # The node is whole by now, whatever was asked for beyond its stop.
        if kwargs["wf"] or kwargs["cv"] is True:
            raise RuntimeError(why)
        if kwargs["cv"] is not None and (beyond := _stopped(folder, kwargs["cv"])) is not None:
            raise RuntimeError(beyond)
        print(why)
    return None


def _solve_into(kwargs, device, asked, files):
    """solve, once the Gmsh mesh `files` of this run is ready: the node it
    solves into."""
    solve_device = _solve_device(device, asked)
    solve_kwargs = {
        **kwargs,
        "_mesh_files": files,
        "_files": {**kwargs["_files"], "device": solve_device},
        "_shared_section": solve_device is not device,
    }
    folder = find(asked, device, files, kwargs["det_name"])
    inputs = None
    if folder is None:
        inputs = {
            "settings": asked,
            "read": _read_of(_solve_kwargs(solve_kwargs, cv=False, wf=False))["read"],
        }
        if (mesh := _mesh_identity(files)) is not None:
            inputs["mesh"] = mesh
        folder = _nodes(device) / nodes.node_of(inputs)
    held = cast("IO[str] | None", nodes.lock(folder))
    try:
        if not (folder / "node.json").is_file():
            from raser.lifecycle.workflow import _commit

            part = nodes.start(folder, "field", inputs, {"code": _commit()}, held)
            _parts({**solve_kwargs, "_run_path": str(part)})
            nodes.finish(part)
        else:
            # Nothing is solved into a node that is not the one asked for.
            if (why := _not_reusable(folder, nodes.read(folder), asked, files)) is not None:
                raise RuntimeError(f"{folder} {why}: remove it and run again")
            _note_code_differs(folder)
            if solve_kwargs["input"] is not None and not _weighting_written(folder, solve_device, asked["voltage"]):
                _complete_import({**solve_kwargs, "_run_path": str(folder)})
            elif solve_kwargs["input"] is not None:
                from raser.core.field import circuit_draw

                circuit_draw.maybe_draw_device_circuit(
                    Detector(kwargs["det_name"], device, files),
                    folder,
                    bias=asked["voltage"],
                    is_tcad=True,
                )
                print(f"{folder}: already solved")
            else:
                _parts(
                    {**solve_kwargs, "_run_path": str(folder), "_raw_device": device}
                )
    finally:
        if held is not None:
            held.close()
    return folder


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
        "iv": _solved(kwargs, "potential", _bias(kwargs)) or _stopped(kwargs["_run_path"], _bias(kwargs)) is not None,
        "cv": _solved(kwargs, "capacitance", cv_at),
        "wf": _solved(kwargs, "weighting", _bias(kwargs))
        and _weighting_written(kwargs["_run_path"], kwargs["_files"]["device"], _bias(kwargs)),
    }
    left = [part for part in named or ["iv", "cv", "wf"] if not have[part]]
    for done, part in enumerate(left):
        at = cv_at if part == "cv" else _bias(kwargs)
        if part != "iv" and _stopped(kwargs["_run_path"], at) is not None:
            continue  # there is no field to find it in: solve says so
        # Another bias in this process can leave the same section mesh behind.
        if done or kwargs.get("_shared_section"):
            _empty_devsim()
        if part == "cv":
            _capacitance(kwargs)
        else:
            _ramp_or_weighting(kwargs, cv=not named, wf=part == "wf")
    if have["wf"] and "wf" not in left:
        from raser.core.field import circuit_draw

        circuit_draw.maybe_draw_device_circuit(
            Detector(
                kwargs["det_name"],
                kwargs.get("_raw_device", kwargs["_files"]["device"]),
                kwargs.get("_mesh_files"),
            ),
            kwargs["_run_path"],
            bias=_bias(kwargs),
            is_tcad=False,
        )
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
    device = _effective_device(options, record["files"]["device"])
    is_imported = record.get("settings", {}).get("imported") is not None
    path = device_file_of_run()
    my_d = signal_device(device, path)
    now = _solved_as(options, my_d)
    solve_device = _solve_device(device, now)
    try:
        # An imported field reads no Gmsh mesh.
        files = (
            {}
            if is_imported
            else _gmsh_files(signal_device(solve_device, path or device["det_name"]))
            or {}
        )
    except FileNotFoundError:
        files = {}  # changed() finds the mesh gone
    if differing := [key for key in now if now[key] != old_settings[key]]:
        return "another " + ", ".join(differing)
    if my_d.device_dict.get("field") != before.device_dict.get("field"):
        return 'other settings under "field" in the device file'
    my_d = signal_device(solve_device, path or device["det_name"], files=files)
    if "read" not in old:
        return None  # nothing was solved yet
    if not is_imported and not models_recorded(old["read"], my_d):
        return "the field was solved before mobility_model, bandgap_narrowing, srh_lifetime or impact_generation was recorded"
    if not is_imported and "defect" in my_d.device_dict and "defect" not in old["read"]["keys"]:
        return "the field was solved without recording the defect block"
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
        imported = nodes.file_digest(kwargs["input"])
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
    if options.get("field.mesh") is not None:
        # A standalone job and its freshness check read the same device snapshot.
        files["device"] = _selected_device(options, files)
        options["field.mesh_id"] = nodes.node_of(files["mesh"])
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
    keys=(
        "field.voltage", "field.irradiation_flux", "field.mode", "field.bandgap_narrowing",
        "field.mesh", "field.mesh_id", "field.own",
    ),
    optional=("field.bandgap_narrowing", "field.mesh", "field.mesh_id", "field.own"),
    nullable=("field.mesh",),
    components={"mesh": "field.mesh"},
    readers={"mesh": read_mesh},
    # field.own: the field settings an experiment has of its own, as one
    # object, which only a field solved for its points is handed.
    # The spacing fingerprint names the view, never the physical field.
    internal=("field.own", "field.mesh_id"),
    sections=("field",),
    scanned=("field",),
    slots={"field.device": "device"},
    open_blocks=("device.srh_lifetime",),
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


def project_of(target, here=True):
    """The project of `raser field <target>`, which holds its config.json,
    the device it reads, its nodes and its points. A target written as a
    path: that of supports.paths. A bare device name: the project
    RASER_PROJECT_PATH gives, when it is set; else, with `here`, the project of the field
    folder the command runs in when its config.json is the field of that
    device; else ./<name>, copied from the built-in template of that name
    when it is not there and there is one; a device with no template makes
    ./<name> at its first run."""
    if target is None:
        return paths.infer_project_root(None)
    if paths.is_path_input(target):
        return paths.infer_project_root(target)
    if os.environ.get("RASER_PROJECT_PATH"):
        return paths.project_root().resolve()
    folder = Path.cwd()
    if here and folder.name == "field" and (folder / "config.json").is_file():
        config = json.loads((folder / "config.json").read_text())
        if config.get("workflow") == WORKFLOW.name and config.get("device") == target:
            return folder.parent
    return paths.named_project(target, device=True)


def _refuse_with_draw(kwargs):
    """Reject solving options on both plotting routes."""
    from raser.stages.stage_commands import disallowed_draw_flags

    flags = disallowed_draw_flags(kwargs, "field")
    if flags:
        raise SystemExit(f"raser field --draw: does not support {', '.join(flags)}")
    if kwargs["det_name"] is not None:
        raise SystemExit("raser field: give a device or an experiment folder, or --draw TARGET, not both")


def _mesh_check_inputs(my_d, files):
    """Canonical inputs that uniquely identify a `field --draw` mesh-check node."""
    inputs = {
        "kind": "field_mesh_check",
        "net_doping_scale": "asinh",
        "doping_layout": "front_implants",
        "det_name": my_d.det_name,
        "dimension": my_d.dimension,
        "axes": list(mesh_axes(my_d)) if my_d.dimension in (1, 2, 3) else None,
        "mesh": my_d.device_dict.get("mesh"),
        "doping": my_d.device_dict.get("doping"),
        "mesh_files": {
            fname: {
                "source": meta.get("source"),
                "sha256": meta["sha256"],
                **(
                    {"fingerprint": meta["fingerprint"]}
                    if "fingerprint" in meta
                    else {}
                ),
            }
            for fname, meta in sorted(files.items())
        },
    }
    for extra in ("outer_edge_section", "boundary_conditions", "hemt_physics"):
        if extra in my_d.device_dict:
            inputs[extra] = my_d.device_dict[extra]
    if my_d.dimension == 1:
        # A one-dimensional mesh has no mesh.png: mesh_doping.png marks its nodes.
        inputs["figures"] = ["mesh_doping"]
    return inputs


def _ready_mesh_check(folder: Path, inputs: dict) -> list[Path] | None:
    """Return existing plot paths when `folder` is a completed mesh_check node
    matching `inputs`, None when `folder` does not exist, or raise RuntimeError
    if `folder` exists but is incomplete or corrupted."""
    if not folder.exists():
        return None
    if not (folder / "node.json").is_file():
        raise RuntimeError(
            f"{folder} has no node.json, it is not a complete field_mesh_check node: "
            f"remove {folder} and run again"
        )
    record = nodes.found(folder, inputs)
    if record is None or record.get("state") != "done":
        raise RuntimeError(
            f"{folder} is not a completed field_mesh_check node: "
            f"remove {folder} and run again"
        )
    stems = tuple(inputs.get("figures", ("mesh", "mesh_doping")))
    missing = [
        f"plots/{stem}{ext}"
        for stem in stems
        for ext in (".png", ".pdf")
        if not (folder / "plots" / f"{stem}{ext}").is_file()
    ]
    if missing:
        raise RuntimeError(
            f"{folder} is missing expected plot(s) {', '.join(missing)}: "
            f"remove {folder} and run again"
        )
    return [folder / "plots" / f"{stem}.png" for stem in stems]


def _draw_mesh_check(drawn: str) -> list[Path]:
    """Run `raser field --draw <device>` into
    `<project>/field/mesh_check/plots/{mesh,mesh_doping}.png`
    (`mesh_doping.png` alone in one dimension)."""
    # devsim is imported only when a mesh is drawn.
    from raser.core.field import mesh_draw as draw_module
    from raser.lifecycle.workflow import _commit

    project = (
        paths.project_root().resolve()
        if os.environ.get("RASER_PROJECT_PATH")
        else project_of(drawn, here=False).resolve()
    )
    # The device of the name, never that the experiments of its project name,
    # found once and then named by its absolute path alone.
    my_d = Detector(device_file(drawn, experiments=False).resolve())
    draw_module.check_drawable(my_d)
    # A sde device has no mesh RASER builds: mesh_draw says so.
    meshed: AbstractContextManager[dict] = (
        nullcontext({}) if my_d.mesher == "sde" else _ready_mesh(my_d)
    )
    with meshed as files:
        # The device read once draws the mesh this run checked.
        my_d.ready_files = dict(files)
        inputs = _mesh_check_inputs(my_d, files)
        node_folder = project / "field" / "mesh_check" / nodes.node_of(inputs)
        held = cast("IO[str] | None", nodes.lock(node_folder, wait=True))
        try:
            existing = _ready_mesh_check(node_folder, inputs)
            if existing is not None:
                plots = nodes.publish_plots(node_folder, node_folder.parent)
                return [plots / path.name for path in existing]
            part = nodes.start(
                node_folder, "field_mesh_check", inputs, {"code": _commit()}, held
            )
            try:
                written = [Path(p) for p in draw_module.draw(my_d, part / "plots")]
            except BaseException:
                shutil.rmtree(part, ignore_errors=True)
                raise
            notes = {"plots": [path.name for path in written]}
            final = nodes.finish(part, notes=notes)
            verified = _ready_mesh_check(final, inputs)
            assert verified is not None
            plots = nodes.publish_plots(node_folder, node_folder.parent)
            return [plots / path.name for path in verified]
        finally:
            if held is not None:
                held.close()


def run(kwargs):
    """raser field <device>: its field; raser field <experiment folder>: the
    fields the points of that experiment need, as its own command would
    solve them before its jobs start; raser field --draw TARGET: saved field
    figures or a device mesh and its net doping, without solving."""
    drawn = kwargs.get("draw")
    destination = kwargs.get("plot_dir")
    if drawn is not None:
        from raser.core.field import field_plots

        _refuse_with_draw(kwargs)
        node = paths.calling_folder() / Path(drawn).expanduser()
        if field_plots.is_saved_field(node):
            if destination is not None:
                destination = paths.calling_folder() / Path(destination).expanduser()
            print(f"raser: redrew figures in {field_plots.redraw(node, destination)}")
            return None
    if destination is not None:
        raise SystemExit("raser field: --plot-dir requires --draw with a saved field directory")
    if drawn is not None:
        for path in _draw_mesh_check(drawn):
            print(f"raser: wrote {path}")
        return None
    if kwargs["det_name"] is None:
        if not (Path.cwd() / "config.json").is_file():
            raise SystemExit(
                "raser field: give a device or an experiment folder, or --draw TARGET"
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

                config = read_config(WORKFLOW, project_path("field"))
                written = config.get("set", {})
                if any(
                    key == "field.device.srh_lifetime"
                    or key.startswith("field.device.srh_lifetime.")
                    for key in (*written, *config.get("scan", {}))
                ):
                    raise ValueError(
                        "field.device.srh_lifetime cannot change a TCAD import"
                    )
                if written.get("field.mesh") is not None or any(
                    value is not None for value in config.get("scan", {}).get("field.mesh", ())
                ):
                    raise ValueError("field.mesh cannot override the mesh of a TCAD import")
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
    folder = folder.resolve()
    with (
        project_root_context(active_project_root(experiment, folder, kwargs), kwargs["_components_of"][words[0]]),
        component_directory(folder),
    ):
        settings = read_config(experiment, folder)
        experiment = of_run(experiment, settings.get("set", {}))
        make_shared(
            experiment,
            {
                **kwargs,
                "det_name": config.get("device"),
                "_device_of_config": True,
                "_application": experiment.application,
            },
            folder,
        )
    return None


def _flux_of_run(my_d, options):
    """The flux of the field a command or a run of the chain takes: its
    option, else that of the device. A flux needs the irradiation model of
    the device: without one the field would be solved as not irradiated."""
    asked = options.get("irradiation_flux")
    flux = float(asked if asked is not None else my_d.irradiation_flux)
    if not math.isfinite(flux) or flux < 0:
        raise ValueError("field.irradiation_flux must be finite and nonnegative")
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
    device = _selected_device(options, files)
    asked = _settings(options, device)
    folder = find(asked, device, device_name=device_file_of_run())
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
    settings = _settings(options, _selected_device(options, files))
    if options.get("field.mesh") is not None:
        options = {**options, "field.mesh_id": nodes.node_of(files["mesh"])}
    try:
        _view(settings, files["device"], folder, options)
    except nodes.Running as running:
        print(f"note: the view of {folder} is not updated: {running}")
    except OSError as error:
        if not isinstance(error, PermissionError) and error.errno not in (errno.EACCES, errno.EROFS, errno.ENOLCK):
            raise
        print(f"note: the view of {folder} is not updated: {error}")


def _device_word(device, path):
    """How `raser field` is given the device of a point whose json is `path`:
    by its name when the name finds that json, else by the path, so that
    the field reads the files beside it."""
    if path is None:
        return device["det_name"]
    try:
        named = device_file(device["det_name"]).resolve()
    except FileNotFoundError:
        named = None  # no json of the name: the path names it
    return device["det_name"] if named == path else str(path)


def refused(options, files):
    """Why a point has no field and solving it again gives none: its ramp
    stopped at the current limit before the bias of the point. None when it
    did not, or when the field is not solved."""
    device = _selected_device(options, files)
    asked = _settings(options, device)
    folder = find(asked, device, device_name=device_file_of_run())
    return None if folder is None else _stopped(folder, asked["voltage"])


def start(kwargs, options, files, iv_only=False):
    """`raser field <device> -bias <bias of the point>` for a field that is
    not ready, of the device file of the point, at the flux of the point;
    its run in a folder of its own, named by all its job reads; as jobs on
    the cluster when the command has -b. With `iv_only` the field and its IV
    alone, -iv; the field settings the experiment has of its own,
    options["own"], are handed as one object, field.own."""
    device = _selected_device(options, files)
    path = device_file_of_run()
    my_d = signal_device(device, path)
    if options.get("mode") is None:
        raise ValueError("config.json has no field.mode")
    # Every setting of the field is given, and the device whole as this
    # point resolved it: the field's own config.json gives none of them.
    words = ["field", _device_word(device, path), "-bias", str(my_d.voltage), "--mode", options["mode"]]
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
    if options.get("field.mesh") is not None:
        overlay["set"]["field.mesh_id"] = nodes.node_of(files["mesh"])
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
        refused=lambda options, files: refused(mine(options), files),
        stamp=lambda options, files: stamp(mine(options), files, iv_only),
        view=lambda options, files: view(mine(options), files, iv_only),
        snapshot_of=lambda options, files: snapshot(mine(options), files, iv_only),
        view_at_of=lambda options, files, folder: view(mine(options), files, iv_only, folder),
        cache=lookup_cache,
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
        metavar="TARGET",
        help="replot a trusted saved field directory or point symlink without importing devsim, "
        "or draw the mesh and net doping of a device name, device.json or project directory "
        "into <project>/field/mesh_check/plots/ (mesh.png, mesh_doping.png; "
        "mesh_doping.png alone in one dimension) without solving",
    )
    parser.add_argument(
        "--plot-dir", metavar="DIR",
        help="write saved field figures to DIR instead of plots/ (HEMT defaults to the node root)",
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
    parser.set_defaults(_run=lambda kwargs: run(kwargs), _project=_project_target, _project_of=Path)


def _project_target(kwargs):
    """The project of a field command: that of the device drawn with --draw,
    once the options it does not take are refused, and whatever field
    folder the command runs in; else that of the device or the folder given."""
    if kwargs.get("plot_dir") is not None:
        return paths.calling_folder()
    if kwargs.get("draw") is not None:
        _refuse_with_draw(kwargs)
        return project_of(kwargs["draw"], here=False)
    return project_of(kwargs["det_name"])
