"""The waveforms slice of a signal job, and its network figures."""

import json
import math
import os
import shutil
from pathlib import Path
from typing import IO
from typing import Any
from typing import cast

import h5py
import numpy as np

from raser.core.current.cal_current import electrode_names
from raser.core.current.currents import read_currents_dt
from raser.core.device import build_device as bdv
from raser.core.device.build_device import device_json
from raser.core.field.circuit_parameters import device_circuit
from raser.core.field.circuit_parameters import device_grid
from raser.core.field.circuit_parameters import device_row
from raser.core.field.circuit_parameters import field_circuit
from raser.core.field.circuit_parameters import part_of_row
from raser.core.field.resistive_layer import shares
from raser.core.readout import draw_chain
from raser.core.readout import draw_network as network_plots
from raser.core.readout.cable import Cable
from raser.core.readout.cable import component_of_snapshot
from raser.core.readout.cable import read_cable
from raser.core.readout.circuit import named_chain
from raser.core.readout.job import write_waveforms
from raser.core.readout.network import impulse_response
from raser.core.readout.pulse_edge import pulse_edges
from raser.core.readout.window import post_window
from raser.lifecycle import nodes
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import _commit
from raser.lifecycle.workflow import active_project_root
from raser.stages import chain as stages_chain
from raser.stages.field import folder_of
from raser.stages.field import signal_device
from raser.stages.files import field_project
from raser.stages.files import output
from raser.supports.paths import project_of
from raser.supports.paths import project_root_context
from raser.supports.paths import work_root

# The network of a resistive layer on a point: 1 fC in one bin of 10 ps.
NETWORK_DT_S = 10e-12
NETWORK_BINS = 2000
NETWORK_CHARGE_C = 1e-15

FIELD_KEYS = ("voltage", "irradiation_flux", "mode")
READOUT_KEYS = ("amplifier", "sheet_resistance")


def cable_of(kwargs, det_name, outputs):
    """The cable.Cable the settings give behind the outputs of the device,
    or None for a read-out without cable.

    kwargs["cable"] is None or missing for no cable; otherwise the name of a
    cable component, or an object with its "name" and "length_m", the length
    [m] of the cable of each output by the name of the output. Every output
    needs a length, a finite number of at least zero.
    """
    given = kwargs.get("cable")
    if given is None:
        return None
    if isinstance(given, str):
        given = {"name": given}
    if "name" not in given:
        raise ValueError("readout.cable needs the name of a cable component")
    lengths = given.get("length_m", {})
    for channel in outputs:
        if channel not in lengths:
            raise ValueError(
                f"readout.cable.length_m.{channel} is missing: give a cable "
                f"length in m for each output of {det_name} ({outputs})"
            )
    unknown = [channel for channel in lengths if channel not in outputs]
    if unknown:
        raise ValueError(
            f"readout.cable.length_m has unknown channels {unknown}; "
            f"the outputs of {det_name} are {outputs}"
        )
    for channel, value in lengths.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError(
                f"readout.cable.length_m.{channel} must be a finite "
                f"non-negative number in m, not {value}"
            )
    snapshot = (kwargs.get("_files") or {}).get("cable")
    component = (
        component_of_snapshot(snapshot)
        if isinstance(snapshot, dict) and "sha256" in snapshot
        else read_cable(given["name"])
    )
    return Cable(
        component,
        {channel: float(lengths[channel]) for channel in outputs},
    )


def window_lengths(kwargs):
    """The lengths [ns] of the baseline before the signal and of the longest
    settling segment after it, from readout.pre_window_ns and
    readout.max_post_window_ns. Both are needed; the first is a finite number
    of at least zero, the second a finite number above zero."""
    pre = kwargs.get("pre_window_ns")
    if pre is None:
        raise ValueError(
            "readout.pre_window_ns is missing: give the length of the baseline "
            "before the signal in ns"
        )
    longest = kwargs.get("max_post_window_ns")
    if longest is None:
        raise ValueError(
            "readout.max_post_window_ns is missing: give the longest settling "
            "segment after the signal in ns"
        )
    if isinstance(pre, bool) or not isinstance(pre, (int, float)) or not math.isfinite(pre) or pre < 0:
        raise ValueError(
            f"readout.pre_window_ns must be a finite non-negative number in ns, not {pre}"
        )
    if (
        isinstance(longest, bool)
        or not isinstance(longest, (int, float))
        or not math.isfinite(longest)
        or longest <= 0
    ):
        raise ValueError(
            f"readout.max_post_window_ns must be a positive finite number in ns, not {longest}"
        )
    return float(pre), float(longest)


def _device_circuit_of(my_d, electrodes, solved_f, row, undepleted, sheet_ohm):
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


def waveforms(kwargs, position=None):
    """The currents through the circuit of the device and the chain the
    amplifier names: readout_<job>.h5. The noise of the circuit is drawn
    with the seed lifecycle gives the slice; a run without seeds has no noise.
    The file says which way the pulse of each output goes.

    A device with a resistive layer has its currents on the RC nodes of the
    layer and is read out on the strips or the pads on it. Its sheet
    resistance is that of its file unless sheet_resistance [Ohm] is
    given; a device without a resistive layer takes none. It takes from
    the field the capacitance of the RC nodes and the undepleted layer, as
    the other devices do.

    Other devices take from the field at their bias the capacitances between
    strips of a row and the undepleted bulk of a planar device; the junction
    capacitance is the measured one of the device file, else that of the
    row or the one the field solved at the bias, else, for now, the
    estimate of the device, until the field solves one at every bias.
    A row of strips solves, for each event, only the strips hit and those
    their charge reaches, as job.write_waveforms widens the part of the row
    part_of_row gives, and the file holds those strips of the event alone.

    With a position, the slice readout.<position> on the file of
    current.<position>; a position that left no currents leaves no file and
    {"events": 0} with its mark."""
    current = "current" if position is None else f"current.{position}"
    device = kwargs.get("_files", {}).get("device")
    my_d = signal_device(device, kwargs.get("det_name")) if device is not None else None
    if position is not None and not os.path.exists(output(kwargs, current)):
        return {"events": 0}
    pre_ns, max_post_ns = window_lengths(kwargs)
    if my_d is None:
        my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])
    electrodes = electrode_names(my_d.read_out_contact, my_d.read_ele_num)
    part_of = None
    sheet_ohm = kwargs.get("sheet_resistance")
    has_layer = "resistive_layer" in my_d.device_dict
    if not has_layer and sheet_ohm is not None:
        raise ValueError(
            f"{my_d.det_name} has no resistive layer to give a sheet "
            f"resistance of {sheet_ohm} Ohm"
        )
    with field_project(kwargs):
        directory = folder_of(kwargs)
    row, solved_f, undepleted = field_circuit(directory, my_d)
    circuit, values = _device_circuit_of(
        my_d, electrodes, solved_f, row, undepleted, sheet_ohm
    )
    if not has_layer and row is not None:

        def part_of(hit, margin):
            return part_of_row(my_d, electrodes, hit, margin, solved_f, row, solved_undepleted=undepleted)

    afe = kwargs.get("_files", {}).get("afe")
    if isinstance(afe, dict) and "stages" in afe and "load" in afe:
        chain = {"stages": afe["stages"], "load": afe["load"]}
    else:
        chain = named_chain(str(kwargs["amplifier"]))
    dt = read_currents_dt(output(kwargs, current))
    if "resistive_layer" in my_d.device_dict:
        farad = float(values["rc_node_capacitance"]["farad"])
    else:
        farad = max(values["junction_capacitance"]["farad"].values())
    post_s = post_window(
        chain,
        farad,
        dt,
        max_post_ns * 1e-9,
    )
    write_waveforms(
        output(kwargs, current),
        output(kwargs, "readout" if position is None else f"readout.{position}"),
        chain,
        circuit,
        kwargs.get("seed"),
        cable_of(kwargs, kwargs["det_name"], list(circuit.outputs)),
        circuit_values=values,
        pulse_edge=pulse_edges(my_d, chain, list(circuit.outputs)),
        part_of=part_of,
        pre_window_s=pre_ns * 1e-9,
        post_window_s=post_s,
    )
    return None


def draw(folder, device, kwargs):
    """Draw the schematics of the parts of the amplifier chain of an
    experiment, or its response to a 1 fC impulse, into
    work/afe/<chain>/plots, and run nothing.

    folder : experiment folder, whose config.json names the chain in
        readout.amplifier.
    device : the device of the experiment, whose capacitance [pF] the response
        on it is that of.
    kwargs : the command line's options; kwargs["draw"] is "schematic" or
        "impulse_response".
    """
    config_file = folder / "config.json"
    config = (
        json.loads(config_file.read_text(encoding="utf-8"))
        if config_file.is_file()
        else {}
    )
    readout_section = config.get("readout")
    chain_name = (
        readout_section.get("amplifier") if isinstance(readout_section, dict) else None
    )
    if not chain_name:
        raise SystemExit(
            f"{folder}: its config.json has no readout.amplifier, the chain --draw draws"
        )
    out = work_root() / "afe" / chain_name / "plots"
    if kwargs["draw"] == "schematic":
        paths = [draw_chain.schematic(chain_name, out)]
    else:
        capacitance_pf = None if device is None else bdv.Detector(device).capacitance
        paths = draw_chain.impulse_responses(chain_name, out, device, capacitance_pf)
    for path in paths:
        print(f"raser: wrote {path}")


def _set_values(items):
    """The addresses and values of --set, json where it parses, text otherwise."""
    values = {}
    for item in items or []:
        address, separator, text = str(item).partition("=")
        if not separator or not address:
            raise ValueError(f"--set {item!r}: give it as <address>=<value>")
        try:
            values[address] = json.loads(text)
        except json.JSONDecodeError:
            values[address] = text
    return values


def _config_sections(config):
    """The field and readout settings of a config.json, its sections, and a
    flat "set" block of addresses where the file has one."""
    field = dict(config.get("field") or {})
    readout = dict(config.get("readout") or {})
    amp_overrides = {}
    for address, value in (config.get("set") or {}).items():
        section, _, key = address.partition(".")
        if section == "field" and key:
            if key == "device" or key.startswith("device."):
                raise ValueError(
                    f"{address}: --draw network does not apply field.device overrides"
                )
            field[key] = value
        elif section == "readout" and key:
            if key.startswith("amplifier."):
                amp_overrides[address] = value
            else:
                readout[key] = value
    if "device" in field and field["device"] is not None:
        raise ValueError(
            "field.device: --draw network does not apply field.device overrides"
        )
    amplifier = readout.get("amplifier")
    if isinstance(amplifier, dict):
        if "name" not in amplifier or not amplifier["name"]:
            raise ValueError(
                "readout.amplifier in config.json must carry 'name'"
            )
        for stage_name, stage_values in amplifier.items():
            if stage_name == "name":
                continue
            if not isinstance(stage_values, dict):
                raise ValueError(
                    f"readout.amplifier.{stage_name} must map element names to values"
                )
            for element_name, element_value in stage_values.items():
                amp_overrides[f"readout.amplifier.{stage_name}.{element_name}"] = (
                    element_value
                )
        readout["amplifier"] = amplifier["name"]
    return field, readout, amp_overrides


def _signal_config(project):
    """config.json of the signal experiment of `project`, empty when it has none."""
    path = Path(project) / "signal" / "config.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _resolve_network_config(target, kwargs=None):
    """The device selector, its project folder, workflow command name,
    config.json, and whether it is an application experiment from an
    experiment folder, a project folder, a device file, or a device name. A
    project folder without a device.json, such as one `raser new --from`
    copies from examples/, is read as its signal experiment folder."""
    folder = Path(target).expanduser()
    redirected = (
        folder.is_dir()
        and not (folder / "config.json").is_file()
        and not (folder / "device.json").is_file()
        and (folder / "signal" / "config.json").is_file()
    )
    if redirected:
        folder = folder / "signal"
    if (folder / "config.json").is_file():
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        device = config.get("device")
        if device is None:
            raise SystemExit(f"{folder / 'config.json'} names no device")
        workflow = " ".join(str(config.get("workflow", "signal")).split()) or "signal"
        if workflow not in WORKFLOWS:
            raise SystemExit(
                f"{folder / 'config.json'}: {workflow!r} is not a workflow; "
                f"known: {sorted(WORKFLOWS)}"
            )
        flow = WORKFLOWS[workflow]
        project = active_project_root(flow, folder, kwargs)
        if redirected and project != Path(target).expanduser().resolve():
            raise SystemExit(
                f"{folder / 'config.json'}: the workflow {workflow!r} is not the "
                f"signal experiment of {target}"
            )
        return device, project, flow.words[0], config, flow.application
    if folder.is_dir() and (folder / "device.json").is_file():
        project = folder.resolve()
        return str(project), project, "signal", _signal_config(project), False
    selector = str(folder) if folder.is_file() else target
    try:
        loaded = device_json(selector)
    except FileNotFoundError:
        raise SystemExit(
            f"{target}: neither an experiment folder (a folder with a config.json) "
            "nor a device; give one of them, e.g. work/<device>/signal or HPK-Si-PiN"
        ) from None
    if not folder.is_file():
        project = project_of(target)
    elif folder.name == "device.json":
        # the device.json of a project lies in that project
        project = folder.parent.resolve()
    else:
        # any other device file keeps its network nodes under the project of
        # its det_name, so that a library component folder is never written to
        project = project_of(loaded.get("det_name", folder.stem))
    return selector, project, "signal", _signal_config(project), False


def _network_config(target):
    """The device selector, its project folder, workflow command name, and
    config.json from an experiment folder, a project folder, a device file,
    or a device name. A project folder without a device.json, such as one
    `raser new --from` copies from examples/, is read as its signal
    experiment folder."""
    return _resolve_network_config(target)[:4]


def _finite(value, address, positive=False):
    """The number `value` of the setting `address`; finite, and above zero
    when `positive`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{address} must be a finite number, not {value!r}")
    if not math.isfinite(value) or (positive and value <= 0):
        raise ValueError(
            f"{address} must be a finite{' positive' if positive else ''} number, not {value!r}"
        )
    return float(value)


def _network_settings(target, overrides, components_of=None, kwargs=None):
    """What --draw network reads: the device, its project, whether it is an
    application experiment, its component roots, the bias, the irradiation flux,
    the field mode, the amplifier chain, the sheet resistance, and all amplifier
    element overrides."""
    device_selector, project, workflow_word, config, application = (
        _resolve_network_config(target, kwargs)
    )
    field, readout, config_amp_overrides = _config_sections(config)
    amp_overrides = dict(config_amp_overrides)
    for address, value in overrides.items():
        section, _, key = address.partition(".")
        if section == "field" and key in FIELD_KEYS:
            field[key] = value
        elif section == "readout" and key == "amplifier":
            readout["amplifier"] = value
            # Replacing the whole amplifier chain clears config element overrides.
            amp_overrides = {
                k: v for k, v in amp_overrides.items() if k in overrides
            }
        elif section == "readout" and key == "sheet_resistance":
            readout["sheet_resistance"] = value
        elif section == "readout" and key.startswith("amplifier."):
            amp_overrides[address] = value
        else:
            raise ValueError(
                f"{address}: --draw network takes field.voltage, "
                "field.irradiation_flux, field.mode, readout.amplifier, "
                "readout.sheet_resistance and readout.amplifier.<stage>.<element>"
            )
    for address, value in (
        ("field.voltage", field.get("voltage")),
        ("field.irradiation_flux", field.get("irradiation_flux")),
        ("field.mode", field.get("mode")),
        ("readout.amplifier", readout.get("amplifier")),
        ("readout.sheet_resistance", readout.get("sheet_resistance")),
    ):
        if isinstance(value, list):
            raise ValueError(
                f"{address} is a scan in this config.json: give one value with --set {address}=<value>"
            )

    components = (components_of or {}).get(workflow_word, ())
    with project_root_context(project, components):
        device = device_json(device_selector)
    det_name = device.get("det_name", str(device_selector))
    voltage = field.get("voltage")
    if voltage is not None:
        voltage = _finite(voltage, "field.voltage")
        device.setdefault("bias", {})["voltage"] = voltage
    flux = field.get("irradiation_flux")
    if flux is not None:
        flux = _finite(flux, "field.irradiation_flux")
    mode = field.get("mode") or "full"
    if mode not in ("full", "semi_fast", "fast"):
        raise ValueError(f"field.mode must be full, semi_fast or fast, not {mode!r}")
    sheet_ohm = readout.get("sheet_resistance")
    if sheet_ohm is not None:
        sheet_ohm = _finite(sheet_ohm, "readout.sheet_resistance", positive=True)
    amplifier = readout.get("amplifier")
    if not amplifier:
        raise ValueError(
            "readout.amplifier is missing: run in an experiment folder, or give "
            "--set readout.amplifier=<chain>"
        )
    return {
        "device_name": det_name,
        "device": device,
        "project": Path(project),
        "application": application,
        "components": components,
        "voltage": voltage,
        "irradiation_flux": flux,
        "mode": mode,
        "amplifier": str(amplifier),
        "sheet_resistance": sheet_ohm,
        "amp_overrides": amp_overrides,
    }


def _amplifier_overrides(chain, amplifier_name, overrides):
    """Change the element values of the chain addressed as
    readout.amplifier.<stage>.<element>=<SI value>.

    The final load stage may be addressed either by its .cir stem name (matching
    `docs/cn/core/readout.md`) or by `"load"`.
    """
    prefix = "readout.amplifier."
    load_stem = str(amplifier_name).split("+")[-1]
    for address, value in overrides.items():
        if not address.startswith(prefix):
            continue
        steps = address[len(prefix):].split(".")
        if len(steps) != 2:
            raise ValueError(
                f"{address}: give a value inside an amplifier as "
                "readout.amplifier.<stage>.<element>=<value>"
            )
        stage_name, element_name = steps
        if stage_name in ("load", load_stem) and stage_name not in chain["stages"]:
            elements = chain["load"]["elements"]
            place = f"the load {load_stem}"
        elif stage_name in chain["stages"]:
            elements = chain["stages"][stage_name]["elements"]
            place = f"the stage {stage_name}"
        else:
            stages = ", ".join([*chain["stages"], load_stem])
            raise ValueError(
                f"{address}: the chain has the stages {stages}, not {stage_name}"
            )
        if element_name not in elements:
            raise ValueError(
                f"{address}: {place} has no element {element_name}"
            )
        element = elements[element_name]
        quantities = [q for q in ("ohm", "farad", "henry", "volt", "gain") if q in element]
        if len(quantities) != 1:
            raise ValueError(
                f"{address}: the element {element_name} of {place} carries no single value to change"
            )
        element[quantities[0]] = _finite(value, address)


def _impulse_point(my_d, spec):
    """The point x, y [um] of --at, one or two finite numbers; a single x
    lies on the middle line y = l_y / 2. None when --at is not given."""
    if spec is None:
        return None
    try:
        numbers = [float(part) for part in str(spec).split(",")]
    except ValueError:
        numbers = []
    if len(numbers) not in (1, 2) or not all(math.isfinite(n) for n in numbers):
        raise ValueError(
            f"--at {spec!r}: give x or x,y in um, one or two finite numbers"
        )
    x_um = numbers[0]
    y_um = numbers[1] if len(numbers) == 2 else float(my_d.l_y) / 2.0
    point = np.array([x_um, y_um], dtype=np.float64)
    shares(my_d, point)  # a point off the RC cells raises here
    return point


def _scan_points(my_d):
    """The middle of every RC cell along x, on the middle line y = l_y / 2."""
    count = int(my_d.x_ele_num)
    pitch = float(my_d.p_x)
    first = (float(my_d.l_x) - count * pitch) / 2.0
    y_um = float(my_d.l_y) / 2.0
    return np.array(
        [[first + (number + 0.5) * pitch, y_um] for number in range(count)],
        dtype=np.float64,
    )


def _write_network_file(path, points_um, voltage, electrodes, values):
    """network.h5 of the points and the voltages, as the docs give it."""
    with h5py.File(str(path), "w") as file:
        file.attrs["dt"] = float(NETWORK_DT_S)
        file.attrs["charge"] = float(NETWORK_CHARGE_C)
        file.attrs.create(
            "electrodes",
            np.asarray(list(electrodes), dtype=h5py.string_dtype()),
            dtype=h5py.string_dtype(),
        )
        file.attrs["device_circuit"] = json.dumps(values, sort_keys=True)
        file.create_dataset(
            "point", data=np.asarray(points_um, dtype=np.float64), dtype="float64"
        )
        file.create_dataset(
            "voltage", data=np.asarray(voltage, dtype=np.float64), dtype="float64"
        )


def _draw_network_figures(folder, my_d, circuit, points_um, voltage, mode, sheet_ohm):
    """The layout, the sharing and the waveforms of a network run, and its
    schematic when the circuit is small enough. Returns the paths written."""
    folder = Path(folder)
    electrodes = list(circuit.outputs)
    written = [
        network_plots.layout(
            my_d,
            folder,
            point_um=points_um[0] if mode == "point" else None,
            sheet_ohm=sheet_ohm,
            scan_y_um=float(my_d.l_y) / 2.0 if mode == "scan" else None,
        )
    ]
    if mode == "scan":
        written.append(
            network_plots.sharing(points_um, voltage, electrodes, NETWORK_DT_S, folder)
        )
        written.append(
            network_plots.waveforms(
                voltage[len(points_um) // 2], electrodes, NETWORK_DT_S, folder
            )
        )
    else:
        written.append(
            network_plots.waveforms(voltage[0], electrodes, NETWORK_DT_S, folder)
        )
    schematic = network_plots.schematic(circuit, folder)
    if schematic is not None:
        written.append(schematic)
    return written


def _network_figures(mode, circuit):
    """The files under plots/ of a node of `mode` for `circuit`: the .png and
    .pdf of the layout, the waveforms and, in a scan, the sharing; and the
    schematic when the circuit is small enough to draw."""
    stems = ["network_layout", "network_waveforms"]
    if mode == "scan":
        stems.append("network_sharing")
    names = [f"{stem}{suffix}" for stem in stems for suffix in (".png", ".pdf")]
    if network_plots.schematic_drawn(circuit):
        names.append("network_schematic.png")
    return names


def _missing_figures(plots, mode, circuit):
    """The figures of `_network_figures` that the folder `plots` lacks."""
    plots = Path(plots)
    return [
        name
        for name in _network_figures(mode, circuit)
        if not (plots / name).is_file()
    ]


def _network_complete(folder, mode, circuit):
    """Whether the node holds its file and every figure its mode draws."""
    folder = Path(folder)
    return (folder / "network.h5").is_file() and not _missing_figures(
        folder / "plots", mode, circuit
    )


def _recover_plots(plots_dir):
    """Undo what an interrupted `_replace_plots` left next to `plots_dir`:
    a `plots.old` is put back when `plots_dir` is gone and removed
    otherwise, and a `plots.part` is removed."""
    plots_dir = Path(plots_dir)
    staging = plots_dir.with_name(plots_dir.name + ".part")
    retired = plots_dir.with_name(plots_dir.name + ".old")
    if retired.exists():
        if plots_dir.exists():
            shutil.rmtree(retired)
        else:
            os.replace(retired, plots_dir)
    if staging.exists():
        shutil.rmtree(staging)


def _replace_plots(plots_dir, my_d, circuit, points_um, voltage, mode, sheet_ohm):
    """Draw all figures into the staging folder `plots.part`, check that it
    holds every figure of `_network_figures`, and only then swap it in for
    `plots_dir`. The old `plots_dir` is moved aside to `plots.old` and put
    back when the swap fails; a failed drawing or check leaves it as it was.
    What an interrupted swap left is recovered first (`_recover_plots`)."""
    plots_dir = Path(plots_dir)
    staging = plots_dir.with_name(plots_dir.name + ".part")
    retired = plots_dir.with_name(plots_dir.name + ".old")
    _recover_plots(plots_dir)
    written = _draw_network_figures(
        staging, my_d, circuit, points_um, voltage, mode, sheet_ohm
    )
    missing = _missing_figures(staging, mode, circuit)
    if missing:
        raise RuntimeError(
            f"{staging}: {', '.join(missing)} not written; {plots_dir} is kept"
        )
    moved = plots_dir.exists()
    if moved:
        os.replace(plots_dir, retired)
    try:
        os.replace(staging, plots_dir)
    except BaseException:
        if moved:
            os.replace(retired, plots_dir)
        raise
    if moved:
        shutil.rmtree(retired)
    return [plots_dir / path.name for path in written]


def draw_network(kwargs):
    """`raser readout --draw network [path]`: the response of the network of
    the resistive layer of a device to a charge on a point, or to a scan of
    the middle line. Writes <project>/network/<node>/ and returns it.

    Point mode comes with --at <x>,<y> [um], a single x for the middle line;
    without --at the point scans the middle line along x, one RC cell at a
    time. Each mode is a node, named by the device, its field, the amplifier
    chain and the points. A node that is already there with its figures is
    reused.
    """
    settings = _network_settings(
        kwargs.get("target", "."),
        _set_values(kwargs.get("set")),
        kwargs.get("_components_of"),
        kwargs,
    )
    det_name = settings["device_name"]
    device = settings["device"]
    my_d = bdv.Detector(det_name, device)
    if "resistive_layer" not in my_d.device_dict:
        raise ValueError(
            f"{det_name} has no resistive_layer: --draw network is only for "
            "devices with a resistive layer"
        )
    point = _impulse_point(my_d, kwargs.get("at"))
    if point is None:
        points_um = _scan_points(my_d)
        mode = "scan"
    else:
        points_um = np.asarray([point], dtype=np.float64)
        mode = "point"

    electrodes = electrode_names(cast(Any, my_d).read_out_contact, my_d.read_ele_num)
    sheet_ohm = settings["sheet_resistance"]
    field_kwargs = {
        "det_name": det_name,
        "_files": {"device": device},
        "bias": None,
        "irradiation_flux": settings["irradiation_flux"],
        "field.mode": settings["mode"],
        "mode": settings["mode"],
        "input": None,
        "umf": False,
    }
    with project_root_context(settings["project"], settings["components"]):
        scoped = stages_chain._of(
            field_kwargs, None, application=settings["application"]
        )
        with field_project(scoped):
            field_dir = folder_of(scoped)
        row, solved_f, undepleted = field_circuit(field_dir, my_d)
        chain = named_chain(settings["amplifier"])
    circuit, values = _device_circuit_of(
        my_d, electrodes, solved_f, row, undepleted, sheet_ohm
    )
    _amplifier_overrides(chain, settings["amplifier"], settings["amp_overrides"])
    outputs = list(circuit.outputs)

    inputs = {
        "device": {"det_name": my_d.det_name, "definition": device},
        "field_node": field_dir.name,
        "amplifier": {"name": settings["amplifier"], "chain": chain},
        "sheet_resistance": sheet_ohm,
        "mode": mode,
        "points_um": points_um.tolist(),
        "dt": NETWORK_DT_S,
        "bins": NETWORK_BINS,
        "charge": NETWORK_CHARGE_C,
    }
    node_dir = Path(settings["project"]) / "network" / nodes.node_of(inputs)
    code = _commit()
    held = cast("IO[str] | None", nodes.lock(node_dir))
    try:
        # an interrupted swap of the figures is undone before the node is judged
        _recover_plots(node_dir / "plots")
        record = nodes.found(node_dir, inputs)
        if record is not None and _network_complete(node_dir, mode, circuit):
            note = nodes.code_differs(record, code)
            if note is not None:
                print(note)
            print(f"{node_dir}: the network is already drawn; reusing its node")
            return node_dir
        if record is not None and (node_dir / "network.h5").is_file():
            note = nodes.code_differs(record, code)
            if note is not None:
                print(note)
            with h5py.File(str(node_dir / "network.h5"), "r") as file:
                points_um = np.asarray(file["point"], dtype=np.float64)
                voltage = np.asarray(file["voltage"], dtype=np.float64)
            written = _replace_plots(
                node_dir / "plots",
                my_d,
                circuit,
                points_um,
                voltage,
                mode,
                sheet_ohm,
            )
            print(f"{node_dir}: the figures are drawn again, the node is reused")
            for path in written:
                print(f"  {path}")
            return node_dir
        if record is not None:
            shutil.rmtree(node_dir)

        part = nodes.start(node_dir, "network", inputs, noted={"code": code}, held=held)
        voltage = impulse_response(
            my_d,
            circuit,
            chain,
            points_um,
            dt=NETWORK_DT_S,
            bins=NETWORK_BINS,
            charge=NETWORK_CHARGE_C,
        )
        _write_network_file(
            part / "network.h5", points_um, voltage, outputs, values
        )
        written = _draw_network_figures(
            part / "plots", my_d, circuit, points_um, voltage, mode, sheet_ohm
        )
        finished = nodes.finish(
            part, state="done", notes={"mode": mode, "points": int(len(points_um))}
        )
    finally:
        if held is not None:
            held.close()
    print(f"{finished}: network of {my_d.det_name}, {len(points_um)} {mode} point(s)")
    for path in written:
        print(f"  {finished / 'plots' / path.name}")
    return finished
