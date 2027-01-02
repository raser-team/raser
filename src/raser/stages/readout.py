"""The waveforms slice of a signal job, and its network figures."""

import hashlib
import json
import math
import os
from pathlib import Path
from typing import IO
from typing import cast

import h5py
import numpy as np

from raser.core.device.geometry import channel_names, electrode_names, layout_rows
from raser.core.current.cal_current import t_bin
from raser.core.current.currents import read_currents_dt
from raser.core.current.drift import drift_window_margin_of
from raser.core.deposit.deposits import drifted
from raser.core.deposit.deposits import read_deposits
from raser.core.device import build_device as bdv
from raser.core.device.build_device import device_json
from raser.core.digitizer.job import DonorWindows
from raser.core.field.circuit_parameters import device_circuit_of
from raser.core.field.circuit_parameters import field_circuit
from raser.core.field.circuit_parameters import part_of_row
from raser.core.model.material import Material
from raser.core.readout import draw_chain
from raser.core.readout import draw_network as network_plots
from raser.core.readout import schematic as schematic_module
from raser.core.readout.cable import cable_of
from raser.core.readout.cable import max_inline_delay_s
from raser.core.readout.circuit import afe_element_value
from raser.core.readout.circuit import afe_has_inline_cable
from raser.core.readout.circuit import amplifier_overrides
from raser.core.readout.circuit import chain_at
from raser.core.readout.circuit import chain_from_afe
from raser.core.readout.circuit import chain_paths
from raser.core.readout.circuit import finite
from raser.core.readout.circuit import named_chain
from raser.core.readout.circuit import read_afe
from raser.core.readout.circuit import read_afe_texts
from raser.core.readout.circuit import read_chain_texts
from raser.core.readout.circuit import read_subcircuit_text
from raser.core.readout.circuit import serializable_chain
from raser.core.readout.circuit import set_afe_element_value
from raser.core.readout.job import write_waveforms
from raser.core.readout.network import NETWORK_CHARGE_C
from raser.core.readout.network import NETWORK_DT_S
from raser.core.readout.network import impulse_point
from raser.core.readout.network import impulse_response
from raser.core.readout.network import network_bins
from raser.core.readout.network import scan_points
from raser.core.readout.network import write_network_file
from raser.core.readout.pulse_edge import pulse_edges
from raser.core.readout.window import post_window
from raser.supports.steps import ceil_step
from raser.lifecycle import nodes
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import _commit
from raser.lifecycle.workflow import active_project_root
from raser.stages import chain as stages_chain
from raser.stages import current as stages_current
from raser.stages.field import folder_of
from raser.stages.field import signal_device
from raser.stages.files import field_project
from raser.stages.files import output
from raser.stages.files import plots
from raser.supports.paths import is_path_input
from raser.supports.paths import named_project
from raser.supports.paths import project_of
from raser.supports.paths import project_root_context
from raser.supports.paths import calling_folder
from raser.supports.paths import refuse_in_templates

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


def _amplifier(kwargs, my_d, outputs=None):
    """The original chain for drawings and a temperature-adjusted copy for solving."""
    afe = kwargs.get("_files", {}).get("afe")
    amp_address = str(kwargs.get("_amplifier_address") or "readout.amplifier")
    det_name = my_d.det_name if my_d is not None else kwargs.get("det_name")
    if isinstance(afe, dict) and "stages" in afe and "load" in afe:
        if outputs is not None:
            chain = chain_from_afe(
                afe,
                list(outputs),
                address=amp_address,
                det_name=det_name,
            )
        else:
            chain = {"stages": afe["stages"], "load": afe["load"]}
        chain_name = str(afe.get("name") or kwargs["amplifier"])
    else:
        raw_amp = kwargs["amplifier"]
        chain_name = str(raw_amp["name"] if isinstance(raw_amp, dict) else raw_amp)
        if outputs is not None and (
            isinstance(raw_amp, dict) or "cable" in chain_name.split("+")
        ):
            chain = named_chain(raw_amp, outputs=list(outputs))
        else:
            chain = named_chain(raw_amp)
    if "amplifier_temperature_K" in kwargs:
        active_chain = chain_at(chain, kwargs["amplifier_temperature_K"])
    elif my_d is not None:
        active_chain = chain_at(
            chain, my_d.device_dict["temperature"], from_device=True
        )
    else:
        active_chain = chain
    return afe, chain_name, chain, active_chain


def _prepare_readout(kwargs, dt: float, my_d=None, *, cache_post_window: bool = False):
    """Resolve the device circuit, amplifier chain, settling post-window [s] and cable."""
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

    afe, chain_name, chain, active_chain = _amplifier(
        kwargs, my_d, list(circuit.outputs)
    )
    if "resistive_layer" in my_d.device_dict:
        farad = float(values["rc_node_capacitance"]["farad"])
    else:
        farad = max(values["junction_capacitance"]["farad"].values())
    job_cache = kwargs.get("_job_cache")
    post_key = (
        (
            "readout.post_window",
            nodes.text(
                {
                    "chain": serializable_chain(active_chain),
                    "farad": farad,
                    "dt": dt,
                    "max_post_ns": max_post_ns,
                }
            ),
        )
        if isinstance(job_cache, dict) and isinstance(active_chain, dict)
        else None
    )
    if post_key is not None and post_key in job_cache:
        post_s = float(job_cache[post_key])
    else:
        post_s = post_window(
            active_chain,
            farad,
            dt,
            max_post_ns * 1e-9,
        )
        if cache_post_window and post_key is not None:
            job_cache[post_key] = post_s
    cable = cable_of(kwargs, kwargs["det_name"], list(circuit.outputs))
    return (
        my_d,
        circuit,
        values,
        part_of,
        afe,
        chain_name,
        chain,
        active_chain,
        farad,
        sheet_ohm,
        pre_ns,
        post_s,
        cable,
    )


def _drift_margin_s(my_d, kwargs: dict, *, cache_in_job: bool = False) -> float:
    """Physical drift-time upper bound [s] for sizing a deferred slot's window."""
    if getattr(my_d, "max_drift_time_ns", None) is not None:
        return drift_window_margin_of(my_d, None, None)
    job_cache = kwargs.get("_job_cache")
    with field_project(kwargs):
        directory = str(folder_of(kwargs))
    margin_key = (
        (
            "readout.drift_margin",
            nodes.text(
                {
                    "field": directory,
                    "det_name": my_d.det_name,
                    "material": my_d.material,
                    "mobility_model": getattr(my_d, "mobility_model", None),
                    "has_avalanche": bool(getattr(my_d, "has_avalanche", False)),
                    "voltage": my_d.voltage,
                    "temperature": my_d.temperature,
                    "l_x": my_d.l_x,
                    "l_y": my_d.l_y,
                    "l_z": my_d.l_z,
                    "irradiation_flux": kwargs.get("irradiation_flux"),
                }
            ),
        )
        if isinstance(job_cache, dict)
        else None
    )
    if isinstance(job_cache, dict) and margin_key is not None and margin_key in job_cache:
        return float(job_cache[margin_key])
    my_f = stages_current.solved(my_d, kwargs)
    mobility = Material(
        my_d.material, mobility_model=getattr(my_d, "mobility_model", None)
    ).cal_mobility
    margin_s = drift_window_margin_of(my_d, my_f, mobility)
    if cache_in_job and isinstance(job_cache, dict) and margin_key is not None:
        job_cache[margin_key] = margin_s
    return margin_s


def donor_duration(
    dt: float,
    pre_ns: float,
    post_s: float,
    cable,
    outputs: list[str],
    drift_margin_s: float = 0.0,
    *,
    chain=None,
) -> tuple[float, int]:
    """Standard ceil_step window duration [s] and bin count for a deferred slot,
    computed strictly from its own pre + post + cable delay + drift upper bound."""
    before = math.ceil(round(pre_ns * 1e-9 / dt, 9))
    after = math.ceil(round(post_s / dt, 9))
    delay = (
        0.0
        if cable is None
        else max((cable.delay_s(name) for name in outputs), default=0.0)
    )
    if chain is not None:
        delay = max(delay, max_inline_delay_s(chain, outputs))
    drift_bins = math.ceil(round(drift_margin_s / dt, 9)) if drift_margin_s > 0 else 0
    base_needed = before + after + math.ceil(round(delay / dt, 9)) + drift_bins
    base_s = base_needed * dt
    duration = ceil_step(base_s) if base_s > 0 else 0.0
    count = max(base_needed, round(duration / dt))
    return duration, count


def donor_windows_from_deposits(
    slot_kwargs: dict,
    slot: str,
    deposits_path: str | os.PathLike,
) -> DonorWindows | None:
    """Compute donor window metadata ``(dt, event, t0, count)`` for ``slot``
    from ``deposit.h5``, its solved field and readout settings before its own
    ``current`` / ``readout`` slices run."""
    deposits = read_deposits(str(deposits_path))
    events = drifted(deposits, slot)
    if not events:
        return None
    my_d = signal_device(slot_kwargs["_files"]["device"], slot_kwargs["det_name"])
    dimension = 1 if my_d.is_plugin() else my_d.dimension
    if dimension is None or dimension not in t_bin:
        raise ValueError(f"{my_d.det_name}: unsupported detector dimension {dimension!r}")
    dt = t_bin[dimension]
    _, circuit, _, _, _, _, chain, _, _, _, pre_ns, post_s, cable = _prepare_readout(
        slot_kwargs, dt, my_d=my_d, cache_post_window=True
    )
    drift_s = _drift_margin_s(my_d, slot_kwargs, cache_in_job=True)
    before = math.ceil(round(pre_ns * 1e-9 / dt, 9))
    _, count = donor_duration(
        dt, pre_ns, post_s, cable, list(circuit.outputs), drift_margin_s=drift_s, chain=chain
    )
    numbers = np.array([record.event for record in events], dtype=np.int64)
    starts = np.array(
        [
            min(
                float(t)
                for det, t in zip(record.detector, record.t, strict=True)
                if det == slot
            )
            - before * dt
            for record in events
        ],
        dtype=np.float64,
    )
    counts = np.full(len(events), count, dtype=np.int64)
    return DonorWindows(dt, numbers, starts, counts)


def waveforms(kwargs, position=None, *, pre_screened_window: bool = False):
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
    For supported amplifiers and loads, noisy resistors use the temperature
    of this slot's device unless amplifier_temperature_K [K] overrides it.
    Device resistors keep their own temperature.
    A row of strips solves, for each event, only the strips hit and those
    their charge reaches, as job.write_waveforms widens the part of the row
    part_of_row gives, and the file holds those strips of the event alone.

    With a position, the slice readout.<position> on the file of
    current.<position>; a position that left no currents leaves no file and
    {"events": 0} with its mark. With `pre_screened_window`, enforces the
    pre-screened standard window duration computed by `donor_duration` from
    this slot's own field and readout settings so donor noise windows and
    deferred waveforms share one exact record length."""
    small_signal = kwargs.get("small_signal", False)
    if not isinstance(small_signal, bool):
        raise ValueError("readout.small_signal must be a boolean")
    if "amplifier_temperature_K" in kwargs:
        finite(
            kwargs["amplifier_temperature_K"],
            "readout.amplifier_temperature_K",
            positive=True,
        )
    current = "current" if position is None else f"current.{position}"
    device = kwargs.get("_files", {}).get("device")
    my_d = signal_device(device, kwargs.get("det_name")) if device is not None else None
    if position is not None and not os.path.exists(output(kwargs, current)):
        if my_d is not None or "amplifier_temperature_K" in kwargs:
            _amplifier(
                kwargs,
                my_d,
                _channels(my_d) if my_d is not None else None,
            )
        return {"events": 0}
    dt = read_currents_dt(output(kwargs, current))
    (
        my_d,
        circuit,
        values,
        part_of,
        afe,
        chain_name,
        chain,
        active_chain,
        farad,
        sheet_ohm,
        pre_ns,
        post_s,
        cable,
    ) = _prepare_readout(kwargs, dt, my_d=my_d)
    min_duration_s = 0.0
    strict_min_duration = False
    if pre_screened_window:
        drift_s = _drift_margin_s(my_d, kwargs, cache_in_job=False)
        min_duration_s, _ = donor_duration(
            dt, pre_ns, post_s, cable, list(circuit.outputs), drift_margin_s=drift_s, chain=chain
        )
        strict_min_duration = True
    slice_name = "readout" if position is None else f"readout.{position}"
    write_waveforms(
        output(kwargs, current),
        output(kwargs, slice_name),
        active_chain,
        circuit,
        kwargs.get("seed"),
        cable,
        circuit_values=values,
        pulse_edge=pulse_edges(my_d, active_chain, list(circuit.outputs)),
        part_of=part_of,
        pre_window_s=pre_ns * 1e-9,
        post_window_s=post_s,
        small_signal=small_signal,
        min_duration_s=min_duration_s,
        strict_min_duration=strict_min_duration,
    )
    _draw_runtime_circuit_plots(
        kwargs,
        my_d,
        chain_name,
        chain,
        afe if isinstance(afe, dict) else None,
        farad,
        circuit,
        sheet_ohm,
        Path(plots(kwargs, slice_name)),
    )
    return None


def _read_cir_snapshots(
    chain_name: str,
) -> tuple[list[tuple[str, str, Path | None]], dict[str, str], list[dict | None]]:
    """Read each `.cir` component of ``chain_name`` once into memory, returning
    ``(part_texts, sha256_digests, hints_by_part)`` from the exact same bytes.
    Inline ``cable`` parts have no `.cir` file and emit ``None`` hints."""
    parts = str(chain_name).split("+")
    if parts[-1] == "cable":
        raise ValueError("A cable must precede the load")
    digests: dict[str, str] = {}
    raw_by_part: dict[str, tuple[bytes, str, Path]] = {}
    items: list[tuple[str, str, Path | None]] = []
    hints_by_part: list[dict | None] = []
    for part in parts:
        if part == "cable":
            items.append(("cable", "", None))
            hints_by_part.append(None)
            continue
        if part not in raw_by_part:
            (_, path), = chain_paths(part)
            path_obj = Path(path)
            raw_bytes = path_obj.read_bytes()
            text = raw_bytes.decode("utf-8")
            digests[part] = hashlib.sha256(raw_bytes).hexdigest()
            raw_by_part[part] = (raw_bytes, text, path_obj)
        _, text, src_path = raw_by_part[part]
        items.append((part, text, src_path))
        hints_by_part.append(schematic_module.read_hints_text(part, text))
    return items, digests, hints_by_part


def _apply_single_stage_overrides(
    stage: dict, stage_name: str, amp_overrides: dict
) -> None:
    """Validate and apply ``readout.amplifier.<stage>.<element>`` overrides on
    a single loadless two-port amplifier stage for ``--draw schematic``."""
    prefix = "readout.amplifier."
    fake_chain = {"stages": {stage_name: stage}, "load": {"elements": {}}}
    for address, value in amp_overrides.items():
        if not address.startswith(prefix):
            continue
        steps = address[len(prefix) :].split(".")
        if len(steps) != 2:
            raise ValueError(
                f"{address}: give a value inside an amplifier as "
                "readout.amplifier.<stage>.<element>=<value>"
            )
        if steps[0] != stage_name:
            raise ValueError(
                f"{address}: the stage is {stage_name}, not {steps[0]}"
            )
        if value is None:
            afe_element_value(fake_chain, steps, address, amplifier_name=stage_name)
        else:
            set_afe_element_value(
                fake_chain, steps, value, address, amplifier_name=stage_name
            )


def _afe_node_snapshot(
    chain_name: str, amp_overrides: dict, mode: str
) -> tuple[dict, dict | None, list, list[dict | None]]:
    """Build canonical fingerprint payload, resolved chain, stage list, and
    layout hints from one in-memory `.cir` read, and validate schematic layout
    before acquiring any node lock.

    A single loadless two-port component (e.g. ``SantaCruz``) is supported only
    for ``--draw schematic`` (including valid ``null`` or numeric overrides on
    that component); multi-part chains and ``impulse_response`` always enforce
    strict stage-to-load port topology."""
    items, digests, hints_by_part = _read_cir_snapshots(chain_name)
    if len(items) == 1 and mode == "schematic":
        part_name, text, src_path = items[0]
        sub = read_subcircuit_text(part_name, text, source=src_path)
        if "out" in sub["ports"]:
            if amp_overrides:
                _apply_single_stage_overrides(sub, part_name, amp_overrides)
            schematic_module.validate_stage(sub, hints_by_part[0])
            return (
                {
                    "name": chain_name,
                    "sha256": digests,
                    "stage": sub,
                },
                None,
                [sub],
                hints_by_part,
            )
    if any(part == "cable" for part, _, _ in items):
        afe_snap = read_afe_texts(chain_name, items, digests)
        if amp_overrides:
            amplifier_overrides(afe_snap, chain_name, amp_overrides)
        probe_outputs: list[str] = ["probe"]
        for stage in afe_snap["stages"].values():
            if isinstance(stage, dict) and stage.get("cable") is True:
                raw_len = stage.get("length_m")
                if isinstance(raw_len, dict) and raw_len:
                    probe_outputs = list(raw_len)
                    break
        chain = chain_from_afe(afe_snap, probe_outputs)
        resolved_stages = [*chain["stages"].values(), chain["load"]]
        if mode == "schematic":
            for stage_obj, hints in zip(resolved_stages, hints_by_part, strict=True):
                schematic_module.validate_stage(stage_obj, hints)
        return (
            {
                "name": chain_name,
                "sha256": digests,
                "stages": afe_snap["stages"],
                "load": afe_snap["load"],
            },
            chain,
            resolved_stages,
            hints_by_part,
        )
    chain = read_chain_texts(items)
    if amp_overrides:
        amplifier_overrides(chain, chain_name, amp_overrides)
    resolved_stages = [*chain["stages"].values(), chain["load"]]
    if mode == "schematic":
        for stage_dict, hints in zip(resolved_stages, hints_by_part, strict=True):
            schematic_module.validate_stage(stage_dict, hints)
    return (
        {
            "name": chain_name,
            "sha256": digests,
            "stages": chain["stages"],
            "load": chain["load"],
        },
        chain,
        resolved_stages,
        hints_by_part,
    )


def _afe_draw_inputs(
    mode: str,
    amp_payload: dict,
    device: str | None = None,
    capacitance_pf: float | None = None,
) -> dict:
    """Canonical node inputs for ``./afe/<chain>/nodes/<P[:12]>/``."""
    if mode == "schematic":
        return {
            "mode": "schematic",
            "layout": "connected",
            "amplifier": amp_payload,
        }
    return {
        "mode": "impulse_response",
        "version": 1,
        "amplifier": amp_payload,
        "device": device,
        "capacitance_pf": None if capacitance_pf is None else float(capacitance_pf),
        "bare_pf": draw_chain.BARE_PF,
        "dt": draw_chain.IMPULSE_DT_S,
        "bins": draw_chain.IMPULSE_BINS,
        "charge": draw_chain.IMPULSE_CHARGE_C,
    }


def _write_plot_bytes(plots_dir: Path, files: dict[str, bytes]) -> None:
    """Write cached figure bytes into ``plots_dir`` after path & template safety checks."""
    refuse_in_templates(plots_dir)
    plots_dir.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        if Path(name).parts != (name,):
            raise ValueError(f"cached figure name must be a single filename, not {name!r}")
        target = plots_dir / name
        if target.parent != plots_dir:
            raise ValueError(f"cached figure {name!r} escapes {plots_dir}")
        refuse_in_templates(target)
        target.write_bytes(content)


def _read_existing_afe_node_plots(
    chain_name: str,
    mode: str,
    amp_payload: dict | None,
    device: str | None = None,
    capacitance_pf: float | None = None,
) -> dict[str, bytes] | None:
    """Read-only lookup of a completed matching ``./afe/<chain>/nodes/<P[:12]>/``
    node (requiring ``stage == 'afe'`` and ``state == 'done'``) so runtime can
    reuse already-drawn circuit figures without writing outside its own slice
    node. Concurrent file disappearance falls back cleanly to local rendering
    while fingerprint conflicts still surface."""
    if amp_payload is None:
        return None
    inputs = _afe_draw_inputs(mode, amp_payload, device, capacitance_pf)
    node_dir = calling_folder() / "afe" / chain_name / "nodes" / nodes.node_of(inputs)
    expected = draw_chain.chain_figures(mode, device)
    try:
        if not node_dir.is_dir():
            return None
        record = nodes.found(node_dir, inputs)
        if record is None or record.get("stage") != "afe" or record.get("state") != "done":
            return None
        plots_dir = node_dir / "plots"
        if any(not (plots_dir / name).is_file() for name in expected):
            return None
        return {name: (plots_dir / name).read_bytes() for name in expected}
    except OSError:
        return None


def _draw_runtime_circuit_plots(
    kwargs: dict,
    my_d,
    chain_name: str,
    chain: dict,
    afe_snapshot: dict | None,
    farad: float,
    circuit,
    sheet_ohm,
    plots_dir: Path,
) -> None:
    """Write the runtime circuit figures into ``<readout_node>/plots/``:
    active amplifier ``schematic`` and ``impulse_response`` (plus device curve
    at effective ``farad``), and for resistive-layer devices ``network_layout``
    (and ``network_schematic`` within size limits). Positions of one job that
    share the chain, its ``.cir`` digests, the device and its capacitance have
    the same figures: they are drawn once, into the node of the first of those
    positions, as ``_job_cache`` notes, and the other nodes get no copy (24
    pads leave one set, not 24). A completed matching
    ``./afe/<chain>/nodes/<P[:12]>/`` node is read instead of solving again."""
    capacitance_pf = float(farad) * 1e12
    job_cache = kwargs.get("_job_cache")
    digests: dict[str, str] | None = None
    hints_by_part: list[dict | None] | None = None
    recorded_digests = (
        dict(afe_snapshot["sha256"])
        if isinstance(afe_snapshot, dict) and isinstance(afe_snapshot.get("sha256"), dict)
        else None
    )
    if recorded_digests is not None:
        digests = recorded_digests
        _, disk_digests, disk_hints = _read_cir_snapshots(chain_name)
        if disk_digests != recorded_digests:
            changed = sorted(
                part
                for part in set(disk_digests) | set(recorded_digests)
                if disk_digests.get(part) != recorded_digests.get(part)
            )
            raise ValueError(
                f"{chain_name}: afe/{', '.join(changed)}.cir changed on disk since the "
                "readout snapshot was recorded"
            )
        hints_by_part = disk_hints
    else:
        try:
            _, disk_digests, disk_hints = _read_cir_snapshots(chain_name)
        except FileNotFoundError:
            disk_digests = None
            disk_hints = None
        if disk_digests is not None:
            digests = disk_digests
            hints_by_part = disk_hints
    serialized = serializable_chain(chain)
    amp_payload = (
        None
        if digests is None
        else {
            "name": chain_name,
            "sha256": digests,
            "stages": (
                afe_snapshot["stages"]
                if isinstance(afe_snapshot, dict) and afe_has_inline_cable(afe_snapshot)
                else serialized["stages"]
            ),
            "load": serialized["load"],
        }
    )

    afe_cache_key = (
        "readout.runtime_afe_plots",
        nodes.text(
            {
                "chain_name": chain_name,
                "sha256": digests,
                "chain": serialized,
                "det_name": my_d.det_name,
                "capacitance_pf": capacitance_pf,
            }
        ),
    )
    # The figures this job has drawn already, each with the plots/ that holds it.
    drawn = job_cache if isinstance(job_cache, dict) else {}
    if afe_cache_key not in drawn:
        schem_bytes = _read_existing_afe_node_plots(
            chain_name, "schematic", amp_payload
        )
        if schem_bytes is not None:
            _write_plot_bytes(plots_dir, schem_bytes)
        elif hints_by_part is not None:
            draw_chain.schematic(
                chain_name, plots_dir, chain=chain, hints_by_part=hints_by_part
            )
        else:
            draw_chain.schematic(chain_name, plots_dir, chain=chain)
        ir_bytes = _read_existing_afe_node_plots(
            chain_name, "impulse_response", amp_payload, my_d.det_name, capacitance_pf
        )
        if ir_bytes is not None:
            _write_plot_bytes(plots_dir, ir_bytes)
        else:
            draw_chain.impulse_responses(
                chain_name, plots_dir, my_d.det_name, capacitance_pf, chain=chain
            )
        drawn[afe_cache_key] = str(plots_dir)

    if "resistive_layer" in my_d.device_dict:
        net_cache_key = (
            "readout.runtime_network_plots",
            nodes.text(
                {
                    "det_name": my_d.det_name,
                    "device": my_d.device_dict,
                    "sheet_ohm": sheet_ohm,
                    "lines": list(circuit.lines),
                    "outputs": circuit.outputs,
                }
            ),
        )
        if net_cache_key not in drawn:
            network_plots.layout(my_d, plots_dir, sheet_ohm=sheet_ohm)
            network_plots.schematic(circuit, plots_dir)
            drawn[net_cache_key] = str(plots_dir)


def _flatten_overrides(prefix: str, values: dict, out: dict) -> None:
    for key, value in values.items():
        address = f"{prefix}.{key}"
        if isinstance(value, dict):
            _flatten_overrides(address, value, out)
        else:
            out[address] = value


def _parse_amplifier_spec(amplifier):
    """Parse ``readout.amplifier`` into ``(chain_name, amp_overrides)``."""
    amp_overrides: dict = {}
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
            _flatten_overrides(f"readout.amplifier.{stage_name}", stage_values, amp_overrides)
        return amplifier["name"], amp_overrides
    return amplifier, amp_overrides


def draw(folder, device, kwargs):
    """Draw the schematics of the parts of the amplifier chain of an
    experiment, or its response to a 1 fC impulse, as individual links in
    ``./afe/<chain>/plots/`` of the current folder, and run
    nothing else.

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
    try:
        nodes.check_name(chain_name)
    except ValueError as exc:
        raise SystemExit(f"{folder}: {exc}") from None
    for address, value in amp_overrides.items():
        if isinstance(value, list):
            raise SystemExit(
                f"{folder}: {address} is a scan ({len(value)} values); "
                f"--draw {mode} requires a single value"
            )
    try:
        amp_payload, chain, resolved_stages, hints_by_part = _afe_node_snapshot(
            chain_name, amp_overrides, mode
        )
    except (FileNotFoundError, ValueError) as exc:
        raise SystemExit(f"{folder}: {exc}") from None

    capacitance_pf = None
    draw_device = None
    if mode == "impulse_response" and device is not None:
        det = bdv.Detector(device)
        draw_device = det.det_name
        capacitance_pf = det.capacitance

    inputs = _afe_draw_inputs(mode, amp_payload, draw_device, capacitance_pf)
    output = calling_folder() / "afe" / chain_name
    node_dir = output / "nodes" / nodes.node_of(inputs)
    figures = draw_chain.chain_figures(mode, draw_device)
    code = _commit()
    held = cast("IO[str] | None", nodes.lock(node_dir))
    try:
        network_plots.recover_plots(node_dir / "plots")
        record = nodes.found(node_dir, inputs)
        if record is not None and record.get("code") != code:
            print(
                f"note: the {record['stage']} figures were drawn by another version of RASER"
            )
        if record is not None and not draw_chain.missing_figures(
            node_dir / "plots", mode, draw_device
        ):
            plots = nodes.publish_plot_files(node_dir, output, figures)
            print(f"{plots}: the {mode} is already drawn; reusing its node")
            for name in figures:
                if name.endswith(".png"):
                    print(f"raser: wrote {plots / name}")
            return node_dir
        if record is not None:
            written = draw_chain.replace_plots(
                node_dir / "plots",
                mode,
                chain_name,
                draw_device,
                capacitance_pf,
                chain=chain,
                stages=resolved_stages if mode == "schematic" else None,
                hints_by_part=hints_by_part if mode == "schematic" else None,
            )
            plots = nodes.publish_plot_files(node_dir, output, figures)
            print(f"{plots}: the figures are drawn again, the node is reused")
            for path in written:
                print(f"raser: wrote {plots / path.name}")
            return node_dir

        part = nodes.start(node_dir, "afe", inputs, noted={"code": code}, held=held)
        written = draw_chain.draw_chain_figures(
            mode,
            chain_name,
            part / "plots",
            draw_device,
            capacitance_pf,
            chain=chain,
            stages=resolved_stages if mode == "schematic" else None,
            hints_by_part=hints_by_part if mode == "schematic" else None,
        )
        missing = draw_chain.missing_figures(part / "plots", mode, draw_device)
        if missing:
            raise RuntimeError(
                f"{part / 'plots'}: {', '.join(missing)} not written"
            )
        notes_dict: dict[str, object] = {"mode": mode, "chain": chain_name}
        if draw_device is not None:
            notes_dict["device"] = draw_device
        finished = nodes.finish(part, state="done", notes=notes_dict)
    finally:
        if held is not None:
            held.close()
    plots = nodes.publish_plot_files(finished, output, figures)
    for path in written:
        print(f"raser: wrote {plots / path.name}")
    return finished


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
        afe_snap = read_afe(settings["amplifier"])
        amplifier_overrides(afe_snap, settings["amplifier"], settings["amp_overrides"])
    circuit, values = device_circuit_of(
        my_d, electrodes, solved_f, row, undepleted, sheet_ohm
    )
    outputs = list(circuit.outputs)
    chain = chain_from_afe(afe_snap, outputs, det_name=my_d.det_name)
    bins = network_bins(chain, outputs, dt=NETWORK_DT_S)

    inputs = {
        "device": {"det_name": my_d.det_name, "definition": device},
        "field_node": field_dir.name,
        "version": 1,
        "amplifier": {"name": settings["amplifier"], "chain": serializable_chain(chain)},
        "sheet_resistance": sheet_ohm,
        "mode": mode,
        "points_um": points_um.tolist(),
        "dt": NETWORK_DT_S,
        "bins": bins,
        "charge": NETWORK_CHARGE_C,
    }
    node_dir = Path(settings["project"]) / "network" / nodes.node_of(inputs)
    figures = network_plots.network_figures(mode, circuit)
    code = _commit()
    held = cast("IO[str] | None", nodes.lock(node_dir))
    try:
        # an interrupted swap of the figures is undone before the node is judged
        network_plots.recover_plots(node_dir / "plots")
        record = nodes.found(node_dir, inputs)
        if record is not None and record.get("code") != code:
            print(
                f"note: the {record['stage']} figures were drawn by another version of RASER"
            )
        if record is not None and network_plots.network_complete(node_dir, mode, circuit):
            plots = nodes.publish_plot_files(node_dir, node_dir.parent, figures)
            print(f"{plots}: the network is already drawn; reusing its node")
            return node_dir
        if record is not None and (node_dir / "network.h5").is_file():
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
            plots = nodes.publish_plot_files(node_dir, node_dir.parent, figures)
            print(f"{plots}: the figures are drawn again, the node is reused")
            for path in written:
                print(f"  {plots / path.name}")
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
            bins=bins,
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
    plots = nodes.publish_plot_files(finished, finished.parent, figures)
    print(f"{plots}: network of {my_d.det_name}, {len(points_um)} {mode} point(s)")
    for path in written:
        print(f"  {plots / path.name}")
    return finished
