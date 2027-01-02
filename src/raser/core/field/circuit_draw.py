"""Equivalent device-circuit schematic and parameter figure for a solved field node."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import secrets
import warnings
from pathlib import Path
from typing import Any

import matplotlib
import matplotlib.patches
import matplotlib.pyplot as plt

from raser.core.device.build_device import Detector
from raser.core.device.geometry import channel_names
from raser.core.device.geometry import mesh_axes
from raser.core.field.circuit_parameters import device_circuit_of
from raser.core.field.circuit_parameters import field_circuit
from raser.core.field.circuit_parameters import undepleted_layer_of
from raser.core.field.device_circuit import DeviceCircuit
from raser.core.field.reading import Reading
from raser.core.field.solved import record_of
from raser.supports import figures


def _unwrap_detector(my_d: Any) -> Any:
    """Return the underlying Detector when `my_d` is wrapped in Reading."""
    target = my_d
    while isinstance(target, Reading):
        target = target._d
    return target


def _detector_at_bias(my_d: Any, bias: float | None) -> Detector:
    """Build an unwrapped Detector copy set to `bias` [V] without touching Reading."""
    raw = _unwrap_detector(my_d)
    voltage = float(raw.voltage if bias is None else bias)
    if voltage == 0.0:
        voltage = 0.0
    device_dict = copy.deepcopy(raw.device_dict)
    if isinstance(device_dict.get("bias"), dict):
        device_dict["bias"]["voltage"] = voltage
    else:
        device_dict["bias"] = {"electrode": "bot", "voltage": voltage}
    files = getattr(raw, "ready_files", None)
    return Detector(raw.definition_path, device_dict=device_dict, files=files)


def _fmt_cap(farad: float) -> str:
    value = abs(float(farad))
    sign = "-" if farad < 0 else ""
    for scale, unit in (
        (1.0, "F"),
        (1e-3, "mF"),
        (1e-6, "μF"),
        (1e-9, "nF"),
        (1e-12, "pF"),
        (1e-15, "fF"),
        (1e-18, "aF"),
    ):
        if value >= scale or unit == "aF":
            return f"{sign}{value / scale:.4g} {unit}"
    return f"{farad:.4g} F"


def _fmt_res(ohm: float) -> str:
    value = abs(float(ohm))
    sign = "-" if ohm < 0 else ""
    for scale, unit in (
        (1e9, "GΩ"),
        (1e6, "MΩ"),
        (1e3, "kΩ"),
        (1.0, "Ω"),
        (1e-3, "mΩ"),
    ):
        if value >= scale or unit == "mΩ":
            return f"{sign}{value / scale:.4g} {unit}"
    return f"{ohm:.4g} Ω"


def _fmt_sheet(ohm: float) -> str:
    return f"{_fmt_res(ohm)}/sq"


def _fmt_cap_area(f_m2: float) -> str:
    # 1 F/m^2 = 1e-6 F/mm^2 = 1e6 pF/mm^2 = 1000 fF/um^2
    pf_mm2 = float(f_m2) * 1e6
    if pf_mm2 >= 1e3:
        return f"{pf_mm2 / 1e3:.4g} nF/mm²"
    return f"{pf_mm2:.4g} pF/mm²"


def _fmt_time(seconds: float) -> str:
    value = abs(float(seconds))
    for scale, unit in (
        (1.0, "s"),
        (1e-3, "ms"),
        (1e-6, "μs"),
        (1e-9, "ns"),
        (1e-12, "ps"),
        (1e-15, "fs"),
    ):
        if value >= scale or unit == "fs":
            return f"{value / scale:.4g} {unit}"
    return f"{seconds:.4g} s"


def _wire(ax, x0: float, y0: float, x1: float, y1: float, *, lw: float = 1.2) -> None:
    ax.plot([x0, x1], [y0, y1], color="black", linewidth=lw, solid_capstyle="round")


def _node(
    ax,
    x: float,
    y: float,
    label: str | None = None,
    *,
    dx: float = 0.0,
    dy: float = 0.16,
    ha: str = "center",
    va: str = "bottom",
    fontsize: float = 8.0,
) -> None:
    ax.plot(x, y, marker="o", markersize=3.5, color="black", zorder=5)
    if label:
        ax.text(
            x + dx, y + dy, label, ha=ha, va=va, fontsize=fontsize, fontweight="bold"
        )


def _ground(ax, x: float, y: float, size: float = 0.28) -> None:
    _wire(ax, x, y, x, y - size * 0.7)
    top = y - size * 0.7
    for idx, frac in enumerate((1.0, 0.62, 0.28)):
        yy = top - idx * size * 0.28
        half = size * 0.55 * frac
        _wire(ax, x - half, yy, x + half, yy, lw=1.3)


def _capacitor_v(
    ax,
    x: float,
    y_top: float,
    y_bot: float,
    label: str,
    *,
    side: str = "right",
    color: str = figures.ELECTRON,
) -> None:
    ym = 0.5 * (y_top + y_bot)
    gap = 0.11
    half = 0.24
    _wire(ax, x, y_top, x, ym + gap)
    _wire(ax, x, ym - gap, x, y_bot)
    ax.plot([x - half, x + half], [ym + gap, ym + gap], color=color, linewidth=2.0)
    ax.plot([x - half, x + half], [ym - gap, ym - gap], color=color, linewidth=2.0)
    offset = 0.34 if side == "right" else -0.34
    ha = "left" if side == "right" else "right"
    ax.text(x + offset, ym, label, ha=ha, va="center", fontsize=7.8, color="#1a1a1a")


def _capacitor_h(
    ax,
    x_left: float,
    x_right: float,
    y: float,
    label: str,
    *,
    side: str = "top",
    color: str = figures.ELECTRON,
) -> None:
    xm = 0.5 * (x_left + x_right)
    gap = 0.10
    half = 0.22
    _wire(ax, x_left, y, xm - gap, y)
    _wire(ax, xm + gap, y, x_right, y)
    ax.plot([xm - gap, xm - gap], [y - half, y + half], color=color, linewidth=2.0)
    ax.plot([xm + gap, xm + gap], [y - half, y + half], color=color, linewidth=2.0)
    dy = 0.30 if side == "top" else -0.30
    va = "bottom" if side == "top" else "top"
    ax.text(xm, y + dy, label, ha="center", va=va, fontsize=7.8, color="#1a1a1a")


def _resistor_v(
    ax,
    x: float,
    y_top: float,
    y_bot: float,
    label: str,
    *,
    side: str = "right",
    color: str = figures.HOLE,
) -> None:
    ym = 0.5 * (y_top + y_bot)
    h = 0.56
    w = 0.28
    _wire(ax, x, y_top, x, ym + h / 2)
    _wire(ax, x, ym - h / 2, x, y_bot)
    ax.add_patch(
        matplotlib.patches.Rectangle(
            (x - w / 2, ym - h / 2),
            w,
            h,
            facecolor="white",
            edgecolor=color,
            linewidth=1.6,
            zorder=4,
        )
    )
    offset = 0.24 if side == "right" else -0.24
    ha = "left" if side == "right" else "right"
    ax.text(x + offset, ym, label, ha=ha, va="center", fontsize=7.8, color="#1a1a1a")


def _resistor_h(
    ax,
    x_left: float,
    x_right: float,
    y: float,
    label: str,
    *,
    side: str = "top",
    color: str = figures.HOLE,
) -> None:
    xm = 0.5 * (x_left + x_right)
    w = 0.56
    h = 0.26
    _wire(ax, x_left, y, xm - w / 2, y)
    _wire(ax, xm + w / 2, y, x_right, y)
    ax.add_patch(
        matplotlib.patches.Rectangle(
            (xm - w / 2, y - h / 2),
            w,
            h,
            facecolor="white",
            edgecolor=color,
            linewidth=1.6,
            zorder=4,
        )
    )
    dy = 0.22 if side == "top" else -0.22
    va = "bottom" if side == "top" else "top"
    ax.text(xm, y + dy, label, ha="center", va=va, fontsize=7.8, color="#1a1a1a")


def _current_source_v(
    ax, x: float, y_top: float, y_bot: float, label: str = "I_ind"
) -> None:
    ym = 0.5 * (y_top + y_bot)
    r = 0.28
    _wire(ax, x, y_top, x, ym + r)
    _wire(ax, x, ym - r, x, y_bot)
    ax.add_patch(
        matplotlib.patches.Circle(
            (x, ym), r, facecolor="white", edgecolor="#333333", linewidth=1.4, zorder=4
        )
    )
    ax.annotate(
        "",
        xy=(x, ym + r * 0.65),
        xytext=(x, ym - r * 0.65),
        arrowprops={"arrowstyle": "->", "color": "#333333", "lw": 1.3},
        zorder=5,
    )
    ax.text(x - 0.36, ym, label, ha="right", va="center", fontsize=7.8, color="#1a1a1a")


def _draw_undepleted_block(
    ax, x_center: float, y_back: float, undepleted: dict[str, Any] | None
) -> float:
    """Draw the back-node connection: direct ground or parallel R_undep || C_undep."""
    if undepleted is None:
        _ground(ax, x_center, y_back)
        return y_back - 0.55
    y_gnd = y_back - 1.45
    x_r = x_center - 0.85
    x_c = x_center + 0.85
    _node(
        ax,
        x_center,
        y_back,
        "undepleted",
        dx=0.14,
        dy=0.10,
        ha="left",
        va="bottom",
        fontsize=7.5,
    )
    _wire(ax, x_r, y_back, x_c, y_back)
    _wire(ax, x_r, y_gnd, x_c, y_gnd)
    _resistor_v(
        ax,
        x_r,
        y_back,
        y_gnd,
        f"R_undep\n{_fmt_res(undepleted['ohm'])}",
        side="left",
    )
    _capacitor_v(
        ax,
        x_c,
        y_back,
        y_gnd,
        f"C_undep\n{_fmt_cap(undepleted['farad'])}",
        side="right",
    )
    _ground(ax, x_center, y_gnd)
    return y_gnd - 0.55


def _parse_spice_branches(circuit: Any) -> dict[str, tuple[str, str, float]]:
    """Parse SPICE element lines into {element_name: (node1, node2, value)}."""
    branches: dict[str, tuple[str, str, float]] = {}
    for line in circuit.lines:
        parts = line.split()
        if len(parts) < 4:
            continue
        name, n1, n2, raw_val = parts[0], parts[1], parts[2], parts[3]
        try:
            val = float(raw_val)
        except ValueError:
            continue
        branches[name] = (n1, n2, val)
    return branches


def _circuit_id(
    det: Detector, voltage: float, circuit: Any, values: dict[str, Any]
) -> str:
    """12-char deterministic fingerprint of the device-circuit inputs and netlist."""
    payload = {
        "device": det.det_name,
        "bias_V": voltage,
        "temperature_K": float(det.device_dict["temperature"]),
        "lines": list(circuit.lines),
        "sources": {k: list(v) for k, v in circuit.sources.items()},
        "outputs": dict(circuit.outputs),
        "values": values,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _atomic_symlink(link_path: Path, target_name: str) -> None:
    """Atomically point `link_path` -> `target_name` (relative in same folder)."""
    tmp_link = link_path.with_name(
        f".{link_path.name}.{os.getpid()}_{secrets.token_hex(4)}.lnk"
    )
    os.symlink(target_name, tmp_link)
    try:
        os.replace(tmp_link, link_path)
    except BaseException:
        if os.path.lexists(tmp_link):
            tmp_link.unlink()
        raise


def draw_electrode_rc(ax, electrode, circuit, rc):
    """Show an actual interval or contacted branch, leaving other branches implicit."""
    branches = _parse_spice_branches(circuit)
    x, y = 2.0, 2.0
    if "segments" in rc:
        first = f"{electrode}_rc0"
        coupled = f"C{first}_coupling" in branches
        layers = [(y, "Implant", "pad"), (y + 1.6, "Metal", "port")] if coupled else [(y, "Metal", "pad")]
        for h, layer, node in layers:
            r = branches[f"R{first}_{node}_line"][2]
            _resistor_h(ax, x, x + 4, h, f"{layer}  {_fmt_res(r)}")
        for i, site in enumerate((x, x + 4)):
            name = f"{electrode}_rc{i}"
            _capacitor_v(ax, site, y, 0, _fmt_cap(branches[f"C{name}_depleted"][2]))
            if coupled:
                _capacitor_v(ax, site, y + 1.6, y, _fmt_cap(branches[f"C{name}_coupling"][2]))
                _node(ax, site, y)
            _node(ax, site, y + 1.6 if coupled else y, f"y{i}")
        _wire(ax, x, 0, x + 4, 0)
        bias = f"    Bias at {rc['bias_end']} y" if "bias_end" in rc else ""
        note = f"First of {rc['segments']} intervals{bias}    Readout at {rc['readout_end']} y"
    else:
        port = circuit.outputs[electrode]
        link = next((r for name, (a, b, r) in branches.items()
                     if name.startswith(("Rxlayer_", "Rylayer_")) and port in (a, b)), None)
        cell = branches[f"Clayer_{electrode}_rc0"][2]
        _capacitor_v(ax, x, y, 0, _fmt_cap(cell))
        if link is not None:
            _resistor_h(ax, x, x + 4, y, _fmt_res(link))
            _node(ax, x, y, "Free cell")
            _node(ax, x + 4, y, "Metal")
        else:
            _node(ax, x, y, "Metal")
        nx, ny = rc["grid"]
        note = f"One of {nx} × {ny} cells    Sheet resistance {_fmt_sheet(rc['sheet_resistance'])}"
    _wire(ax, x - 1.5, 0, x, 0)
    _wire(ax, x - 1.5, y, x, y)
    _current_source_v(ax, x - 1.5, y, 0)
    bulk = None
    if "R_undepleted" in branches:
        bulk = {"ohm": branches["R_undepleted"][2], "farad": branches["C_undepleted"][2]}
    floor = _draw_undepleted_block(ax, x, 0, bulk)
    ax.text(x + 2, floor - 0.3, f"{electrode}    {note}", ha="center", va="top", fontsize=8)
    ax.set_xlim(-2.5, 10.5)
    ax.set_ylim(floor - 0.9, 4.5 if "segments" in rc else 3.2)


def _draw_planar_schematic(
    ax, electrodes: list[str], circuit: Any, values: dict[str, Any]
) -> None:
    branches = _parse_spice_branches(circuit)
    el0 = electrodes[0]
    dep_vals = [
        branches[f"C{el}_depleted"][2]
        for el in electrodes
        if f"C{el}_depleted" in branches
    ]
    if not dep_vals:
        dep_vals = list(values["junction_capacitance"]["farad"].values())
    distinct = list(dict.fromkeys(dep_vals))
    c_text = (
        _fmt_cap(distinct[0])
        if len(distinct) == 1
        else f"{_fmt_cap(min(distinct))}..{_fmt_cap(max(distinct))}"
    )
    pad_node = circuit.sources[el0][1]
    out_node = circuit.outputs[el0]
    pad_label = pad_node if len(electrodes) == 1 else f"{pad_node} (×{len(electrodes)})"

    y_top = 3.2
    y_back = 1.6
    _wire(ax, 1.4, y_top, 3.0, y_top)
    _wire(ax, 1.4, y_back, 3.0, y_back)
    _current_source_v(ax, 1.4, y_top, y_back, "I_ind")
    _capacitor_v(ax, 3.0, y_top, y_back, f"C_dep\n{c_text}", side="right")
    _node(ax, 3.0, y_top, pad_label, dy=0.20)

    x_out = 3.0
    rb_branch = branches.get(f"R{el0}_bias")
    if rb_branch is not None:
        x_rb = 4.55
        _wire(ax, x_out, y_top, x_rb, y_top)
        _node(ax, x_rb, y_top)
        _resistor_v(
            ax, x_rb, y_top, y_back, f"R_bias\n{_fmt_res(rb_branch[2])}", side="right"
        )
        _ground(ax, x_rb, y_back)
        x_out = x_rb
    cpl_branch = branches.get(f"C{el0}_coupling")
    if cpl_branch is not None:
        x_next = x_out + 1.55
        _capacitor_h(
            ax, x_out, x_next, y_top, f"C_cpl\n{_fmt_cap(cpl_branch[2])}", side="top"
        )
        x_out = x_next
    else:
        x_next = x_out + 1.6
        _wire(ax, x_out, y_top, x_next, y_top)
        x_out = x_next
    out_label = (
        f"Readout ({out_node})"
        if len(electrodes) == 1
        else f"Readout ({out_node}, ×{len(electrodes)})"
    )
    _node(
        ax,
        x_out,
        y_top,
        out_label,
        dx=0.14,
        dy=0.0,
        ha="left",
        va="center",
        fontsize=8.0,
    )

    y_low = _draw_undepleted_block(ax, 2.2, y_back, values.get("undepleted_layer"))
    ax.set_xlim(0.1, x_out + 2.2)
    ax.set_ylim(y_low - 0.15, y_top + 1.05)


def _between_farads(values: dict[str, Any]) -> list[float]:
    """Return [C_1, C_2, ...] [F] from values['between_electrodes'] (empty if none)."""
    between = values.get("between_electrodes")
    if not isinstance(between, dict):
        return []
    raw = between.get("farad")
    if isinstance(raw, (list, tuple)):
        return [float(item) for item in raw]
    return []


def _draw_strip_row_schematic(
    ax, electrodes: list[str], circuit: Any, values: dict[str, Any]
) -> None:
    branches = _parse_spice_branches(circuit)
    between_f = _between_farads(values)
    shown = electrodes[:3]
    has_rb = any(f"R{name}_bias" in branches for name in shown)
    has_cpl = any(f"C{name}_coupling" in branches for name in shown)
    rb_offset = 1.55
    step = 4.3 if has_rb else 2.5
    xs = [1.8 + step * idx for idx in range(len(shown))]
    y_top = 3.2
    y_back = 1.6

    # Shared back rail
    _wire(ax, xs[0] - 0.55, y_back, xs[-1] + 0.35, y_back)
    y_ro = y_top + (1.25 if has_cpl else 0.55)
    for idx, (x, name) in enumerate(zip(xs, shown)):
        dep_branch = branches.get(f"C{name}_depleted")
        c_back = (
            dep_branch[2]
            if dep_branch is not None
            else values["junction_capacitance"]["farad"][name]
        )
        _wire(ax, x - 0.55, y_top, x, y_top)
        _current_source_v(ax, x - 0.55, y_top, y_back, "" if idx else "I_ind")
        _capacitor_v(ax, x, y_top, y_back, f"C_back\n{_fmt_cap(c_back)}", side="right")
        _node(ax, x, y_top, name, dx=-0.12, dy=0.14, ha="right", fontsize=7.5)

        rb_branch = branches.get(f"R{name}_bias")
        if rb_branch is not None:
            x_rb = x + rb_offset
            _wire(ax, x, y_top, x_rb, y_top)
            _resistor_v(
                ax,
                x_rb,
                y_top,
                y_back,
                f"R_bias\n{_fmt_res(rb_branch[2])}" if idx == 0 else "R_bias",
                side="right",
            )
            _ground(ax, x_rb, y_back)

        cpl_branch = branches.get(f"C{name}_coupling")
        if cpl_branch is not None:
            _capacitor_v(
                ax,
                x,
                y_ro,
                y_top,
                f"C_cpl\n{_fmt_cap(cpl_branch[2])}" if idx == 0 else "C_cpl",
                side="right",
            )
            _node(ax, x, y_ro, None)
            ax.text(x, y_ro + 0.14, "→ RO", ha="center", va="bottom", fontsize=7.0)
        else:
            _wire(ax, x, y_top, x, y_ro)
            ax.text(x, y_ro + 0.08, "→ RO", ha="center", va="bottom", fontsize=7.0)

    if len(between_f) >= 1 and len(xs) >= 2:
        c1_branch = branches.get(f"C{shown[0]}_{shown[1]}")
        c1_val = _fmt_cap(c1_branch[2] if c1_branch is not None else between_f[0])
        for x0, x1 in zip(xs, xs[1:]):
            x_start = x0 + (rb_offset if has_rb else 0.0)
            _capacitor_h(ax, x_start, x1, y_top, f"C1\n{c1_val}", side="top")
            metals = branches.get(f"C{shown[0]}_port_{shown[1]}_port")
            if metals is not None:
                _capacitor_h(ax, x0, x1, y_ro, f"C1 metal\n{_fmt_cap(metals[2])}", side="bottom")
    if len(between_f) >= 2 and len(xs) >= 3:
        c2_branch = branches.get(f"C{shown[0]}_{shown[2]}")
        c2_val = _fmt_cap(c2_branch[2] if c2_branch is not None else between_f[1])
        y_arc = y_ro + 0.55
        _wire(ax, xs[0], y_top, xs[0] - 0.18, y_top)
        _wire(ax, xs[0] - 0.18, y_top, xs[0] - 0.18, y_arc)
        _wire(ax, xs[2], y_top, xs[2] + 0.18, y_top)
        _wire(ax, xs[2] + 0.18, y_top, xs[2] + 0.18, y_arc)
        _capacitor_h(
            ax, xs[0] - 0.18, xs[2] + 0.18, y_arc, f"C2 = {c2_val}", side="top"
        )
        y_upper = y_arc + 0.70
    else:
        y_upper = y_ro + 0.65

    if len(electrodes) > len(shown):
        ax.text(
            xs[-1] + (rb_offset + 0.9 if has_rb else 0.75),
            y_top,
            f"… ({len(electrodes)} strips)",
            ha="left",
            va="center",
            fontsize=8.0,
            style="italic",
        )
    y_low = _draw_undepleted_block(
        ax, 0.5 * (xs[0] + xs[-1]), y_back, values.get("undepleted_layer")
    )
    ax.set_xlim(0.4, xs[-1] + (rb_offset + 2.6 if has_rb else 2.8))
    ax.set_ylim(y_low - 0.15, y_upper)


def _representative_resistors(circuit: Any) -> list[float]:
    """Return sorted unique positive resistive-layer branch resistor values [Ohm]."""
    branches = _parse_spice_branches(circuit)
    seen: list[float] = []
    for name, (_, _, val) in branches.items():
        if name.startswith(("Rlayer", "Rxlayer", "Rylayer")) and val > 0:
            if not any(math.isclose(val, prev, rel_tol=1e-6) for prev in seen):
                seen.append(val)
    return sorted(seen)


def _draw_resistive_schematic(
    ax, layer: dict[str, Any], circuit: Any, values: dict[str, Any]
) -> None:
    rc_cap = values["rc_node_capacitance"]["farad"]
    sheet = values["sheet_resistance"]["ohm"]
    coupling_area = values.get("coupling_per_area_f_m2")
    is_grid = "pads" in layer
    n_out = len(layer["pads"] if is_grid else layer["strips"])
    n_gnd = len(layer.get("grounded", {}))
    seg_rs = _representative_resistors(circuit)
    if seg_rs:
        r_label = (
            f"R_seg\n{_fmt_res(seg_rs[0])}"
            if len(seg_rs) == 1
            else f"R_seg\n{_fmt_res(seg_rs[0])}..{_fmt_res(seg_rs[-1])}"
        )
    else:
        r_label = f"R_sq\n{_fmt_sheet(sheet)}"

    xs = [1.5, 3.7, 5.9]
    y_layer = 3.0
    y_back = 1.5
    _wire(ax, xs[0] - 0.45, y_back, xs[-1] + 0.35, y_back)
    for idx, x in enumerate(xs):
        _wire(ax, x - 0.45, y_layer, x, y_layer)
        _current_source_v(ax, x - 0.45, y_layer, y_back, "" if idx else "I_ind")
        _capacitor_v(
            ax,
            x,
            y_layer,
            y_back,
            f"C_cell\n{_fmt_cap(rc_cap)}" if idx == 0 else "C_cell",
            side="right",
        )
        _node(ax, x, y_layer, f"RC{idx}", dy=-0.30 if idx == 1 else 0.16, fontsize=7.5)

    _resistor_h(ax, xs[0], xs[1], y_layer, r_label, side="top")
    _resistor_h(ax, xs[1], xs[2], y_layer, "R_seg", side="top")

    # Illustrative readout tap at center node
    if coupling_area is not None:
        _capacitor_v(
            ax,
            xs[1],
            y_layer + 1.25,
            y_layer,
            f"C_cpl\n{_fmt_cap_area(coupling_area)}",
            side="right",
        )
        _node(
            ax,
            xs[1],
            y_layer + 1.25,
            f"Readout ({n_out} {'pads' if is_grid else 'strips'})",
            dy=0.14,
            fontsize=7.8,
        )
        y_upper = y_layer + 2.05
    else:
        _wire(ax, xs[1], y_layer, xs[1], y_layer + 0.75)
        _node(
            ax,
            xs[1],
            y_layer + 0.75,
            f"DC Readout ({n_out} {'pads' if is_grid else 'strips'})",
            dy=0.14,
            fontsize=7.8,
        )
        y_upper = y_layer + 1.55

    ax.text(
        xs[0] - 0.45,
        y_upper - 0.22,
        f"Schematic RC ladder (R_sheet = {_fmt_sheet(sheet)})",
        ha="left",
        va="top",
        fontsize=7.6,
        style="italic",
        color="#444444",
    )

    if n_gnd > 0 and is_grid:
        _wire(ax, xs[2], y_layer, xs[2] + 0.9, y_layer)
        _ground(ax, xs[2] + 0.9, y_layer)
        ax.text(
            xs[2] + 0.9,
            y_layer + 0.15,
            f"GND ({n_gnd})",
            ha="center",
            va="bottom",
            fontsize=7.2,
        )
    elif n_gnd > 0:
        contacts = layer["grounded"]
        # The RC nodes run from 0 to the last one any strip or grounded span reaches.
        count = 1 + max(
            int(span[1]) for spans in (layer["strips"], contacts) for span in spans.values()
        )
        for side, x, names in (
            (
                "left",
                xs[0] - 0.9,
                [name for name, span in contacts.items() if span[0] == 0],
            ),
            (
                "right",
                xs[-1] + 0.9,
                [name for name, span in contacts.items() if span[1] == count - 1],
            ),
        ):
            if names:
                _wire(ax, xs[0] if side == "left" else xs[-1], y_layer, x, y_layer)
                _ground(ax, x, y_layer)
                ax.text(
                    x,
                    y_layer + 0.15,
                    f"GND ({', '.join(names)})",
                    ha="center",
                    va="bottom",
                    fontsize=7.2,
                )
        interior = [
            f"{name} {span}"
            for name, span in contacts.items()
            if span[0] != 0 and span[1] != count - 1
        ]
        if interior:
            ax.text(
                xs[0] - 0.45,
                y_upper - 0.50,
                f"Grounded: {', '.join(interior)}",
                ha="left",
                va="top",
                fontsize=7.2,
            )

    y_low = _draw_undepleted_block(ax, xs[1], y_back, values.get("undepleted_layer"))
    ax.set_xlim(0.3, xs[-1] + 1.8)
    ax.set_ylim(y_low - 0.15, y_upper)


def _parameter_rows(
    det: Detector,
    voltage: float,
    electrodes: list[str],
    circuit: Any,
    values: dict[str, Any],
) -> list[tuple[str, str, str]]:
    branches = _parse_spice_branches(circuit)
    rows: list[tuple[str, str, str]] = [
        (
            "Bias / Temperature",
            f"{voltage:g} V / {float(det.device_dict['temperature']):g} K",
            "field",
        ),
    ]
    if "resistive_layer" in det.device_dict:
        rc = values["rc_node_capacitance"]
        sr = values["sheet_resistance"]
        rows.append(("RC-node capacitance", _fmt_cap(rc["farad"]), rc["from"]))
        rows.append(("Sheet resistance", _fmt_sheet(sr["ohm"]), sr["from"]))
        seg_rs = _representative_resistors(circuit)
        if seg_rs:
            shown_r = ", ".join(_fmt_res(v) for v in seg_rs[:3])
            if len(seg_rs) > 3:
                shown_r += f" .. {_fmt_res(seg_rs[-1])}"
            rows.append(("SPICE R branches", shown_r, "netlist"))
        if values.get("coupling_per_area_f_m2") is not None:
            rows.append(
                (
                    "Coupling dielectric",
                    _fmt_cap_area(values["coupling_per_area_f_m2"]),
                    "device file",
                )
            )
        rows.append(
            (
                "Topology (schematic)",
                f"{len(electrodes)} RC nodes, {len(circuit.outputs)} outputs, {len(circuit.lines)} SPICE elements",
                "grid" if det.is_pixel else "row",
            )
        )
    else:
        jc = values["junction_capacitance"]
        vals = list(jc["farad"].values())
        uniq = list(dict.fromkeys(vals))
        c_summary = (
            _fmt_cap(uniq[0])
            if len(uniq) == 1
            else f"{_fmt_cap(min(vals))} .. {_fmt_cap(max(vals))}"
        )
        between_f = _between_farads(values)
        if between_f:
            rows.append(("Total strip capacitance", c_summary, jc["from"]))
            back_vals = [
                branches[f"C{el}_depleted"][2]
                for el in electrodes
                if f"C{el}_depleted" in branches
            ]
            if back_vals:
                back_summary = (
                    _fmt_cap(back_vals[0])
                    if len(set(back_vals)) == 1
                    else f"{_fmt_cap(min(back_vals))} .. {_fmt_cap(max(back_vals))}"
                )
                rows.append(("Backplane C_back (netlist)", back_summary, "netlist"))
            parts = ", ".join(
                f"neighbour{idx}: {_fmt_cap(val)}"
                for idx, val in enumerate(between_f, start=1)
            )
            between_src = (values.get("between_electrodes") or {}).get("from", "field")
            rows.append(("Inter-strip coupling", parts, between_src))
        else:
            rows.append(("Junction capacitance", c_summary, jc["from"]))
        if values.get("bias_resistance") is not None:
            rows.append(
                (
                    "Bias resistance",
                    _fmt_res(values["bias_resistance"]["ohm"]),
                    "device file",
                )
            )
        if values.get("coupling_capacitance") is not None:
            rows.append(
                (
                    "Coupling capacitance",
                    _fmt_cap(values["coupling_capacitance"]["farad"]),
                    values["coupling_capacitance"]["from"],
                )
            )
        if values.get("metal_resistance") is not None:
            rows.append(("Metal resistance (R/3)", _fmt_res(values["metal_resistance"]["ohm"]), "device file"))
        if values.get("between_ports") is not None:
            ports = values["between_ports"]
            rows.append(
                (
                    "Between read-outs",
                    f"{ports['farad_per_cm'] * 1e12:.4g} pF/cm at {ports['frequency_hz'] / 1e3:g} kHz",
                    "netlist",
                )
            )
        rows.append(
            (
                "Topology",
                f"{len(circuit.sources)} inputs, {len(circuit.outputs)} outputs, {len(circuit.lines)} SPICE elements"
                if "electrode_rc" in values else
                f"{len(electrodes)} electrodes, {len(circuit.outputs)} outputs, {len(circuit.lines)} SPICE elements",
                det.electrodes,
            )
        )
    undep = values.get("undepleted_layer")
    if undep is None:
        rows.append(("Undepleted layer", "none (fully depleted)", "field / device"))
    else:
        tau = undep["ohm"] * undep["farad"]
        tau_text = f", τ = {_fmt_time(tau)}" if math.isfinite(tau) else ""
        rows.append(
            (
                "Undepleted layer",
                f"R = {_fmt_res(undep['ohm'])}, C = {_fmt_cap(undep['farad'])}{tau_text}",
                undep["from"],
            )
        )
    return rows


def render_saved(file: Path, plots_dir: Path) -> None:
    """Render a recorded circuit without constructing a detector or a new netlist."""
    data = json.loads(file.read_text(encoding="utf-8"))
    if "rows" not in data:
        warnings.warn(f"{file}: missing circuit plot inputs, leaving old figure intact", stacklevel=2)
        return
    voltage, cid = data["bias_V"], data["circuit_id"]
    circuit = DeviceCircuit(tuple(data["lines"]), data["sources"], data["outputs"])
    electrodes, values = data["electrodes"], data["values"]
    matplotlib.rcParams.update(figures.STYLE)
    figure = plt.figure(figsize=(8.4, 5.9), layout="constrained")
    grid = figure.add_gridspec(2, 1, height_ratios=[1.55, 1.0])
    ax_sch = figure.add_subplot(grid[0])
    ax_tbl = figure.add_subplot(grid[1])

    ax_sch.set_aspect("equal")
    ax_sch.axis("off")
    if "electrode_rc" in values:
        draw_electrode_rc(ax_sch, electrodes[0], circuit, values["electrode_rc"])
    elif data["resistive_layer"] is not None:
        _draw_resistive_schematic(ax_sch, data["resistive_layer"], circuit, values)
    elif _between_farads(values):
        _draw_strip_row_schematic(ax_sch, electrodes, circuit, values)
    else:
        _draw_planar_schematic(ax_sch, electrodes, circuit, values)
    ax_sch.set_title(
        f"{data['device']}: equivalent device circuit ({voltage:g} V, circuit {cid})",
        fontsize=10.5,
    )

    ax_tbl.axis("off")
    rows = data["rows"]
    table = ax_tbl.table(
        cellText=[[k, v, src] for k, v, src in rows],
        colLabels=["Parameter", "Value", "Source"],
        colWidths=[0.28, 0.54, 0.18],
        loc="center",
        cellLoc="left",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(8.5)
    table.scale(1.0, 1.35)
    for (r, _c), cell in table.get_celld().items():
        cell.set_edgecolor("#cccccc")
        if r == 0:
            cell.set_facecolor("#e8eff6")
            cell.set_text_props(weight="bold")
        elif r % 2 == 0:
            cell.set_facecolor("#f8fafc")

    figures.save(figure, plots_dir, "device_circuit", (voltage, "V"), cid)


def draw_device_circuit(
    my_d: Any,
    folder: str | Path,
    bias: float | None = None,
    *,
    sheet_ohm: float | None = None,
) -> Path:
    """Draw `<folder>/plots/device_circuit_<V>V_<C[:12]>.{png,pdf,json}` from
    `field_circuit` and `device_circuit_of`, and point the convenience symlink
    `device_circuit_<V>V.{png,pdf}` at it so distinct circuit configurations on
    the same solved field node never overwrite or shadow each other."""
    det = _detector_at_bias(my_d, bias)
    voltage = float(det.voltage) if det.voltage is not None else 0.0
    if voltage == 0.0:
        voltage = 0.0
    row, solved_f, undepleted = field_circuit(folder, det)
    electrodes = channel_names(det)
    circuit, values = device_circuit_of(
        det, electrodes, solved_f, row, undepleted, sheet_ohm
    )
    cid = _circuit_id(det, voltage, circuit, values)
    plots_dir = Path(folder) / "plots"
    plots_dir.mkdir(parents=True, exist_ok=True)
    stem_plain = figures.file_name("device_circuit", (voltage, "V"))
    stem_id = figures.file_name("device_circuit", (voltage, "V"), cid)
    png_id = plots_dir / f"{stem_id}.png"
    pdf_id = plots_dir / f"{stem_id}.pdf"
    meta_id = plots_dir / f"{stem_id}.json"
    png_link = plots_dir / f"{stem_plain}.png"
    pdf_link = plots_dir / f"{stem_plain}.pdf"

    if not (png_id.is_file() and pdf_id.is_file() and meta_id.is_file()):
        tmp_meta = meta_id.with_name(
            f".{meta_id.name}.{os.getpid()}_{secrets.token_hex(4)}.tmp"
        )
        tmp_meta.write_text(
            json.dumps(
                {
                    "device": det.det_name,
                    "electrodes": electrodes,
                    "rows": _parameter_rows(det, voltage, electrodes, circuit, values),
                    "resistive_layer": det.device_dict.get("resistive_layer"),
                    "bias_V": voltage,
                    "circuit_id": cid,
                    "lines": list(circuit.lines),
                    "sources": {k: list(v) for k, v in circuit.sources.items()},
                    "outputs": dict(circuit.outputs),
                    "values": values,
                },
                indent=2,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_meta, meta_id)
        render_saved(meta_id, plots_dir)

    _atomic_symlink(png_link, png_id.name)
    _atomic_symlink(pdf_link, pdf_id.name)
    return png_link


def _circuit_applicable(det: Detector, *, is_tcad: bool = False) -> bool:
    """Whether `det` defines a detector equivalent readout circuit to draw."""
    dd = det.device_dict
    if dd.get("direct_edep"):
        return False
    if "hemt_physics" in dd or "outer_edge_section" in dd:
        return False
    if "resistive_layer" in dd:
        layer = dd["resistive_layer"]
        needed = "pads" if det.is_pixel else "strips"
        if not isinstance(layer, dict) or needed not in layer:
            return False
    if (
        is_tcad
        and det.is_strip
        and len(det.read_out_contact) == 1
        and det.read_ele_num > 1
        and "resistive_layer" not in dd
    ):
        # TCAD imports do not solve stitched inter-strip row couplings.
        return False
    return True


def maybe_draw_device_circuit(
    my_d: Any,
    folder: str | Path,
    bias: float | None = None,
    *,
    is_tcad: bool = False,
) -> Path | None:
    """Draw `device_circuit_<V>V_<C[:12]>.{png,pdf,json}` (and link
    `device_circuit_<V>V.{png,pdf}`) when `my_d` defines a readout circuit and
    `folder` has recorded the required solved field data at that bias.

    Missing files for a quantity that `node.json` already records as solved are
    never silently skipped; they raise the underlying corruption diagnostic."""
    raw = _unwrap_detector(my_d)
    if not _circuit_applicable(raw, is_tcad=is_tcad):
        return None
    det = _detector_at_bias(raw, bias)
    voltage = float(det.voltage) if det.voltage is not None else 0.0
    if voltage == 0.0:
        voltage = 0.0
    solved = record_of(folder).get("solved", {})
    if voltage not in solved.get("weighting", []):
        return None
    if "z" in mesh_axes(det) and undepleted_layer_of(det)[1] != "device file":
        if voltage not in solved.get("undepleted", []):
            return None
    return draw_device_circuit(det, folder, bias=voltage)
