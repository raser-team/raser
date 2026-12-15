"""The waveforms slice of a signal job, and its network figures."""

import json
import math
import os
from pathlib import Path
from typing import IO
from typing import cast

import h5py
import numpy as np

from raser.core.device.geometry import channel_names, electrode_names, layout_rows
from raser.core.current.currents import read_currents_dt
from raser.core.device import build_device as bdv
from raser.core.device.build_device import device_json
from raser.core.field.circuit_parameters import device_circuit_of
from raser.core.field.circuit_parameters import field_circuit
from raser.core.field.circuit_parameters import part_of_row
from raser.core.readout import draw_chain
from raser.core.readout import draw_network as network_plots
from raser.core.readout.cable import cable_of
from raser.core.readout.circuit import amplifier_overrides
from raser.core.readout.circuit import finite
from raser.core.readout.circuit import named_chain
from raser.core.readout.job import write_waveforms
from raser.core.readout.network import NETWORK_BINS
from raser.core.readout.network import NETWORK_CHARGE_C
from raser.core.readout.network import NETWORK_DT_S
from raser.core.readout.network import impulse_point
from raser.core.readout.network import impulse_response
from raser.core.readout.network import scan_points
from raser.core.readout.network import write_network_file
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
from raser.supports.paths import is_path_input
from raser.supports.paths import named_project
from raser.supports.paths import project_of
from raser.supports.paths import project_root_context
from raser.supports.paths import calling_folder

FIELD_KEYS = ("voltage", "irradiation_flux", "mode")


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


def _channels(my_d):
    if layout_rows(my_d):
        return channel_names(my_d)
    return electrode_names(my_d.read_out_contact, my_d.read_ele_num)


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
    electrodes = _channels(my_d)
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
    circuit, values = device_circuit_of(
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


def _parse_amplifier_spec(amplifier):
    """Parse ``readout.amplifier`` into ``(chain_name, amp_overrides)``."""
    amp_overrides = {}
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
        return amplifier["name"], amp_overrides
    return amplifier, amp_overrides


def draw(folder, device, kwargs):
    """Draw the schematics of the parts of the amplifier chain of an
    experiment, or its response to a 1 fC impulse, into
    ./afe/<chain>/plots of the current folder, and run nothing.

    folder : experiment folder, whose config.json names the chain in
        readout.amplifier.
    device : the device of the experiment, whose capacitance [pF] the response
        on it is that of.
    kwargs : the command line's options; kwargs["draw"] is "schematic" or
        "impulse_response".
    """
    mode = kwargs["draw"]
    config_file = folder / "config.json"
    config = (
        json.loads(config_file.read_text(encoding="utf-8"))
        if config_file.is_file()
        else {}
    )
    readout_section = config.get("readout")
    raw_amplifier = (
        readout_section.get("amplifier") if isinstance(readout_section, dict) else None
    )
    if not raw_amplifier:
        raise SystemExit(
            f"{folder}: its config.json has no readout.amplifier, the chain --draw draws"
        )
    try:
        chain_name, amp_overrides = _parse_amplifier_spec(raw_amplifier)
    except ValueError as exc:
        raise SystemExit(f"{folder}: {exc}") from None
    if isinstance(chain_name, list):
        raise SystemExit(
            f"{folder}: readout.amplifier is a scan ({len(chain_name)} chains); "
            f"--draw {mode} requires a single amplifier chain"
        )
    if not isinstance(chain_name, str) or not chain_name.strip():
        raise SystemExit(
            f"{folder}: readout.amplifier must be a chain name string or override object, "
            f"not {raw_amplifier!r}"
        )
    for address, value in amp_overrides.items():
        if isinstance(value, list):
            raise SystemExit(
                f"{folder}: {address} is a scan ({len(value)} values); "
                f"--draw {mode} requires a single value"
            )
    chain = None
    if amp_overrides:
        try:
            chain = named_chain(chain_name)
            amplifier_overrides(chain, chain_name, amp_overrides)
        except ValueError as exc:
            raise SystemExit(f"{folder}: {exc}") from None
    out = calling_folder() / "afe" / chain_name / "plots"
    if mode == "schematic":
        paths = [
            draw_chain.schematic(chain_name, out)
            if chain is None
            else draw_chain.schematic(chain_name, out, chain=chain)
        ]
    else:
        capacitance_pf = None if device is None else bdv.Detector(device).capacitance
        paths = (
            draw_chain.impulse_responses(chain_name, out, device, capacitance_pf)
            if chain is None
            else draw_chain.impulse_responses(
                chain_name, out, device, capacitance_pf, chain=chain
            )
        )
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
    """The field and readout sections of a config.json, including amplifier
    element overrides nested inside readout.amplifier."""
    field = dict(config.get("field") or {})
    readout = dict(config.get("readout") or {})
    amp_overrides = {}
    if "device" in field and field["device"] is not None:
        raise ValueError(
            "field.device: --draw network does not apply field.device overrides"
        )
    if "amplifier" in readout and readout["amplifier"] is not None:
        readout["amplifier"], amp_overrides = _parse_amplifier_spec(
            readout["amplifier"]
        )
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
    copies from the built-in templates, is read as its signal experiment folder."""
    # A bare name is first its project, copied from its built-in template
    # when there is one, so that its signal experiment is read.
    given = Path(target).expanduser() if is_path_input(target) else named_project(target, device=True)
    folder = given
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
        if redirected and project != given.resolve():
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
            "nor a device; give one of them, e.g. HPK-Si-PiN/signal or HPK-Si-PiN"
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
        voltage = finite(voltage, "field.voltage")
        device.setdefault("bias", {})["voltage"] = voltage
    flux = field.get("irradiation_flux")
    if flux is not None:
        flux = finite(flux, "field.irradiation_flux")
    mode = field.get("mode") or "full"
    if mode not in ("full", "semi_fast", "fast"):
        raise ValueError(f"field.mode must be full, semi_fast or fast, not {mode!r}")
    sheet_ohm = readout.get("sheet_resistance")
    if sheet_ohm is not None:
        sheet_ohm = finite(sheet_ohm, "readout.sheet_resistance", positive=True)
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
    point = impulse_point(my_d, kwargs.get("at"))
    if point is None:
        points_um = scan_points(my_d)
        mode = "scan"
    else:
        points_um = np.asarray([point], dtype=np.float64)
        mode = "point"

    electrodes = _channels(my_d)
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
    circuit, values = device_circuit_of(
        my_d, electrodes, solved_f, row, undepleted, sheet_ohm
    )
    amplifier_overrides(chain, settings["amplifier"], settings["amp_overrides"])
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
        network_plots.recover_plots(node_dir / "plots")
        record = nodes.found(node_dir, inputs)
        if record is not None and network_plots.network_complete(node_dir, mode, circuit):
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
            written = network_plots.replace_plots(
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
            raise FileNotFoundError(
                f"{node_dir / 'network.h5'} is missing from recorded network node {node_dir}"
            )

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
        write_network_file(
            part / "network.h5", points_um, voltage, outputs, values
        )
        written = network_plots.draw_network_figures(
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
