"""Figures of the response of the network of a resistive layer to an impulse:
how the read-outs share it, their waveforms, the circuit of the device, and the
physical layout of the layer."""

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

import matplotlib.patches
import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.transforms import Bbox

from raser.core.device.geometry import outside_opening
from raser.core.field.circuit_draw import draw_electrode_rc
from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_M
from raser.core.field.circuit_parameters import sheet_resistance
from raser.supports import figures
from raser.supports.paths import refuse_in_templates

from . import schematic as schematic_module
from .network import NETWORK_DT_S, scan_points

# The largest network whose schematic can be drawn in a few seconds. Measured
# on lxlogin: 1D 40 nodes draws in 0.63 s and 2D 4x4 (16 nodes) in 0.36 s,
# whereas 2D 6x6 (36 nodes) and 20x20 (400 nodes) stall > 15 s in the path
# search over grid loops. The layout is drawn for any size.
MAX_SCHEMATIC_1D_NODES = 40
MAX_SCHEMATIC_2D_NODES = 16
MAX_SCHEMATIC_ELEMENTS = 80

# The line styles of the read-out waveforms, cycled over the read-outs. Pads
# symmetric about the impulse carry identical waveforms, and a later line in
# the same style as an earlier one would hide it completely.
WAVEFORM_LINESTYLES = ("-", "--", "-.", ":")

# where the elements of the network are drawn, by the start of their names,
# and the grid step in that direction. Three steps give adjacent columns and
# vertical branches enough room for their two-line value labels.
HINTS = (
    (("Rxlayer_", "Rlayer_"), "right", 3),
    (("Rylayer_",), "up", 3),
    (("Clayer_",), "down", 3),
    (("Cpad_",), "up", 3),
)


def sharing(points_um, voltage, electrodes, dt, folder):
    """Draw how the read-outs share an impulse, as a function of its place,
    into folder/network_sharing.png, and return that path.

    points_um : the points of the impulses [um], shape (points, 2),
        (points, 1) or (points,); the varying coordinate is the abscissa.
    voltage : output voltages [V], shape (points, outputs, bins).
    electrodes : names of the read-outs, in the order of the second axis of
        voltage.
    dt : width of a time bin [s].
    folder : where the figure is written.

    Left: the largest absolute value of the waveform of each read-out [mV].
    Right: the integral of the waveform [mV ns].
    """
    points = np.asarray(points_um, dtype=np.float64).reshape(len(voltage), -1)
    along_y = points.shape[1] == 2 and np.ptp(points[:, 0]) == 0 and np.ptp(points[:, 1]) > 0
    coordinate = "y" if along_y else "x"
    x_um = points[:, 1 if along_y else 0]
    amplitude_mv = np.abs(voltage).max(axis=-1) / figures.UNIT["mV"]
    integral = voltage.sum(axis=-1) * dt / (figures.UNIT["mV"] * figures.UNIT["ns"])
    colors = figures.series(len(electrodes), ordered=False)
    figure, (left, right) = figures.new(1, 2)
    for number, name in enumerate(electrodes):
        left.plot(x_um, amplitude_mv[:, number], color=colors[number], label=name)
        right.plot(x_um, integral[:, number], color=colors[number])
    for axis in (left, right):
        axis.set_xlabel(figures.label(f"{coordinate} of the impulse", "um"))
    left.set_ylabel(figures.label("Amplitude", "mV"))
    right.set_ylabel("Integral of the waveform [mV ns]")
    left.legend()
    return figures.save(figure, folder, "network_sharing")


def waveforms(voltage, electrodes, dt, folder):
    """Draw the waveforms of the read-outs for one impulse into
    folder/network_waveforms.png, and return that path.

    voltage : output voltages [V], shape (outputs, bins).
    electrodes : names of the read-outs, in the order of the first axis of
        voltage.
    dt : width of a time bin [s].
    folder : where the figure is written.

    Each read-out takes its colour from the Okabe-Ito palette and its line
    style from WAVEFORM_LINESTYLES, so that read-outs with identical waveforms
    stay apart.

    The time axis reaches 1.5 times the last moment at which a read-out is
    above 1 % of the largest absolute voltage, at most the whole window; a
    window of zeros is drawn whole.
    """
    voltage = np.asarray(voltage, dtype=np.float64)
    bins = voltage.shape[-1]
    time_ns = (np.arange(bins) + 0.5) * dt / figures.UNIT["ns"]
    colors = figures.series(len(electrodes), ordered=False)
    figure, axis = figures.new()
    for number, name in enumerate(electrodes):
        axis.plot(
            time_ns,
            voltage[number] / figures.UNIT["mV"],
            color=colors[number],
            linestyle=WAVEFORM_LINESTYLES[number % len(WAVEFORM_LINESTYLES)],
            label=name,
        )
    peak = np.abs(voltage).max()
    limit_ns = time_ns[-1] + 0.5 * dt / figures.UNIT["ns"]
    if peak > 0:
        above = np.flatnonzero((np.abs(voltage) > 0.01 * peak).any(axis=0))
        limit_ns = min(1.5 * time_ns[above[-1]], limit_ns)
    axis.set_xlim(0, limit_ns)
    axis.set_xlabel(figures.label("Time", "ns"))
    axis.set_ylabel(figures.label("Amplitude", "mV"))
    axis.legend()
    return figures.save(figure, folder, "network_waveforms")


def _edges(length_um, count, pitch_um):
    """The two boundaries of `count` cells of `pitch_um`, centred on `length_um`."""
    first = (length_um - count * pitch_um) / 2.0
    return first, first + count * pitch_um


def _rectangle(axis, x0, x1, y0, y1, **style):
    axis.add_patch(matplotlib.patches.Rectangle((x0, y0), x1 - x0, y1 - y0, **style))


def _row_span(name, value):
    """One span (first, last) of a 1D strip or grounded contact, matching device_row."""
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or any(isinstance(item, bool) or not isinstance(item, int) for item in value)
    ):
        raise ValueError(
            f"contact {name!r} of a 1D resistive layer must be [first, last], not {value!r}"
        )
    return int(value[0]), int(value[1])


def _grid_rect(name, value):
    """One rectangle (x_first, x_last, y_first, y_last), matching device_grid."""
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 4
        or any(isinstance(item, bool) or not isinstance(item, int) for item in value)
    ):
        raise ValueError(
            f"contact {name!r} of a 2D resistive layer must be "
            f"[x_first, x_last, y_first, y_last], not {value!r}"
        )
    return int(value[0]), int(value[1]), int(value[2]), int(value[3])


def _grid_rects(name, value):
    """The list of rectangles of a 2D grounded contact, matching device_grid."""
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(
            f"grounded contact {name!r} of a 2D resistive layer must be a list "
            f"of [x_first, x_last, y_first, y_last] rectangles, not {value!r}"
        )
    return [_grid_rect(name, rect) for rect in value]


def layout_geometry(my_d):
    """Physical rectangles [um] of the RC grid, read-out contacts and grounded
    contacts of a device with a resistive layer, matching `resistive_layer._along`.

    Returns a dict with:
    - `is_grid`: True for 2D pads, False for 1D strips
    - `length_x`, `length_y`: device dimensions [um]
    - `count_x`, `count_y`, `pitch_x`, `pitch_y`: RC cell counts and pitches [um]
    - `x_bounds`, `y_bounds`: (first_edge, last_edge) of the centred RC array [um]
    - `readouts`: dict mapping pad/strip name to (x0, x1, y0, y1) [um]
    - `grounded`: dict mapping grounded contact name to list of (x0, x1, y0, y1) [um]
    """
    layer = my_d.device_dict.get("resistive_layer")
    if layer is None:
        raise ValueError(
            f"{my_d.det_name} has no resistive_layer: the layout is only for "
            "devices with a resistive layer"
        )
    is_grid = "pads" in layer
    if is_grid:
        count_x, count_y = int(my_d.x_ele_num), int(my_d.y_ele_num)
        pitch_x, pitch_y = float(my_d.p_x), float(my_d.p_y)
    elif "strips" in layer:
        count_x, count_y = int(my_d.x_ele_num), 1
        pitch_x, pitch_y = float(my_d.p_x), float(my_d.l_y)
    else:
        raise ValueError(
            f"the resistive_layer of {my_d.det_name} has neither pads nor strips"
        )
    length_x, length_y = float(my_d.l_x), float(my_d.l_y)
    first_x, last_x = _edges(length_x, count_x, pitch_x)
    first_y, last_y = _edges(length_y, count_y, pitch_y)

    readouts = {}
    if is_grid:
        for name, span in layer["pads"].items():
            x_first, x_last, y_first, y_last = _grid_rect(name, span)
            readouts[str(name)] = (
                first_x + x_first * pitch_x,
                first_x + (x_last + 1) * pitch_x,
                first_y + y_first * pitch_y,
                first_y + (y_last + 1) * pitch_y,
            )
    else:
        for name, span in layer["strips"].items():
            x_first, x_last = _row_span(name, span)
            readouts[str(name)] = (
                first_x + x_first * pitch_x,
                first_x + (x_last + 1) * pitch_x,
                0.0,
                length_y,
            )

    grounded = {}
    for name, value in (layer.get("grounded") or {}).items():
        if is_grid:
            grounded[str(name)] = [
                (
                    first_x + x_first * pitch_x,
                    first_x + (x_last + 1) * pitch_x,
                    first_y + y_first * pitch_y,
                    first_y + (y_last + 1) * pitch_y,
                )
                for x_first, x_last, y_first, y_last in _grid_rects(name, value)
            ]
        else:
            x_first, x_last = _row_span(name, value)
            grounded[str(name)] = [
                (
                    first_x + x_first * pitch_x,
                    first_x + (x_last + 1) * pitch_x,
                    0.0,
                    length_y,
                )
            ]

    return {
        "is_grid": is_grid,
        "length_x": length_x,
        "length_y": length_y,
        "count_x": count_x,
        "count_y": count_y,
        "pitch_x": pitch_x,
        "pitch_y": pitch_y,
        "x_bounds": (first_x, last_x),
        "y_bounds": (first_y, last_y),
        "readouts": readouts,
        "grounded": grounded,
    }


@contextmanager
def _measurement_renderer(figure):
    """Draw `figure` and yield a renderer without replacing a non-Agg canvas."""
    canvas = figure.canvas
    if hasattr(canvas, "get_renderer"):
        canvas.draw()
        yield canvas.get_renderer()
        return
    agg_canvas = FigureCanvasAgg(figure)
    try:
        agg_canvas.draw()
        yield agg_canvas.get_renderer()
    finally:
        figure.set_canvas(canvas)


def _place_readout_labels(
    figure,
    axis,
    readouts,
    *,
    is_grid,
    length_x,
    length_y,
    pitch_x,
    pitch_y,
    point_um,
    scan_y_um,
):
    """Place each readout label clear of the impulse star, other pads, and scan line."""
    label_specs = []
    for name, rect in readouts.items():
        x0, x1, y0, y1 = rect
        cx = (x0 + x1) / 2.0
        cy = (y0 + y1) / 2.0
        artist = axis.text(
            cx,
            cy,
            name,
            rotation=0 if is_grid else 90,
            ha="center",
            va="center",
            fontsize=10,
            color="black",
            bbox={"facecolor": "white", "alpha": 0.85, "edgecolor": "none", "pad": 0.8},
            zorder=4,
        )
        label_specs.append((name, rect, artist))

    if not label_specs:
        return

    with _measurement_renderer(figure) as renderer:
        axes_box = axis.get_window_extent(renderer)
        measured_boxes = []
        for name, rect, artist in label_specs:
            patch = artist.get_bbox_patch()
            box = (
                patch.get_window_extent(renderer)
                if patch is not None
                else artist.get_window_extent(renderer)
            )
            measured_boxes.append(
                (name, rect, artist, float(box.width), float(box.height))
            )

    inv = axis.transData.inverted()
    origin_data = inv.transform((0.0, 0.0))

    star_px = None
    star_box = None
    px = py = 0.0
    if point_um is not None:
        point = np.asarray(point_um, dtype=np.float64).reshape(-1)
        px = float(point[0])
        py = float(point[1]) if point.size > 1 else length_y / 2.0
        sx_px, sy_px = axis.transData.transform((px, py))
        star_px = (float(sx_px), float(sy_px))
        # Star marker is 12 pt with 0.8 pt edge; keep at least 4 pt of clearance.
        star_r_px = (6.0 + 0.8 + 4.0) * figure.dpi / 72.0
        star_box = Bbox.from_extents(
            sx_px - star_r_px,
            sy_px - star_r_px,
            sx_px + star_r_px,
            sy_px + star_r_px,
        )

    pad_px = 4.0 * figure.dpi / 72.0
    pad_delta = inv.transform((pad_px, pad_px))
    gap_x = abs(float(pad_delta[0] - origin_data[0]))
    gap_y = abs(float(pad_delta[1] - origin_data[1]))

    pad_boxes = {}
    pad_margin_px = 2.0 * figure.dpi / 72.0
    for name, (x0, x1, y0, y1), _ in label_specs:
        p0 = axis.transData.transform((x0, y0))
        p1 = axis.transData.transform((x1, y1))
        pad_boxes[name] = Bbox.from_extents(
            min(p0[0], p1[0]) - pad_margin_px,
            min(p0[1], p1[1]) - pad_margin_px,
            max(p0[0], p1[0]) + pad_margin_px,
            max(p0[1], p1[1]) + pad_margin_px,
        )

    placed_boxes: list[Bbox] = []
    for name, (x0, x1, y0, y1), artist, box_w_px, box_h_px in measured_boxes:
        cx = (x0 + x1) / 2.0
        cy = (y0 + y1) / 2.0
        data_span = inv.transform((box_w_px, box_h_px))
        half_w = abs(float(data_span[0] - origin_data[0])) / 2.0
        half_h = abs(float(data_span[1] - origin_data[1])) / 2.0

        def cand_box_px(cand_x: float, cand_y: float) -> Bbox:
            c_px = axis.transData.transform((cand_x, cand_y))
            return Bbox.from_bounds(
                float(c_px[0]) - box_w_px / 2.0,
                float(c_px[1]) - box_h_px / 2.0,
                box_w_px,
                box_h_px,
            )

        center_box = cand_box_px(cx, cy)
        near_star = False
        if point_um is not None:
            if is_grid:
                near_star = (
                    x0 - 0.5 * pitch_x <= px <= x1 + 0.5 * pitch_x
                    and y0 - 0.5 * pitch_y <= py <= y1 + 0.5 * pitch_y
                ) or (star_box is not None and center_box.overlaps(star_box))
            else:
                near_star = (
                    x0 - 0.5 * pitch_x <= px <= x1 + 0.5 * pitch_x
                    and abs(py - cy) < max(0.18 * length_y, half_h)
                ) or (star_box is not None and center_box.overlaps(star_box))

        hits_scan_center = (
            scan_y_um is not None and abs(float(scan_y_um) - cy) < half_h + gap_y
        )
        hits_other_center = any(
            center_box.overlaps(other_box)
            for other_name, other_box in pad_boxes.items()
            if other_name != name
        ) or any(center_box.overlaps(other_label) for other_label in placed_boxes)

        if not near_star and not hits_scan_center and not hits_other_center:
            placed_boxes.append(center_box)
            continue

        if is_grid:
            candidates = [
                (cx, cy),
                (cx, y1 + half_h + gap_y),
                (cx, y0 - half_h - gap_y),
                (x0 - half_w - gap_x, cy),
                (x1 + half_w + gap_x, cy),
                (x0 - half_w - gap_x, y1 + half_h + gap_y),
                (x1 + half_w + gap_x, y1 + half_h + gap_y),
                (x0 - half_w - gap_x, y0 - half_h - gap_y),
                (x1 + half_w + gap_x, y0 - half_h - gap_y),
                (cx, y0 + 0.22 * (y1 - y0)),
                (cx, y1 - 0.22 * (y1 - y0)),
            ]
        else:
            candidates = [
                (cx, cy),
                (cx, 0.72 * length_y),
                (cx, 0.22 * length_y),
                (cx, 0.86 * length_y),
                (cx, 0.14 * length_y),
                (x0 - half_w - gap_x, cy),
                (x1 + half_w + gap_x, cy),
            ]

        def score(cand: tuple[float, float]):
            cand_x, cand_y = cand
            cbox = cand_box_px(cand_x, cand_y)
            clear_star = star_box is None or not cbox.overlaps(star_box)
            clear_labels = not any(cbox.overlaps(prev) for prev in placed_boxes)
            clear_pads = not any(
                cbox.overlaps(other_box)
                for other_name, other_box in pad_boxes.items()
                if other_name != name
            )
            clear_scan = (
                scan_y_um is None or abs(float(scan_y_um) - cand_y) >= half_h + gap_y
            )
            in_axes = (
                cbox.x0 >= axes_box.x0
                and cbox.x1 <= axes_box.x1
                and cbox.y0 >= axes_box.y0
                and cbox.y1 <= axes_box.y1
            )
            in_device = (
                cand_x - half_w >= 0.0
                and cand_x + half_w <= length_x
                and cand_y - half_h >= 0.0
                and cand_y + half_h <= length_y
            )
            if star_px is not None:
                c_px = axis.transData.transform((cand_x, cand_y))
                dist_px = float(np.hypot(c_px[0] - star_px[0], c_px[1] - star_px[1]))
            else:
                dist_px = 0.0
            return (
                clear_star,
                clear_labels,
                clear_pads,
                clear_scan,
                in_axes,
                in_device,
                dist_px,
            )

        best_x, best_y = max(candidates, key=score)
        artist.set_position((best_x, best_y))
        placed_boxes.append(cand_box_px(best_x, best_y))


def _electrode_layout(device, folder, point, scan):
    """Geometry of independent strips or contacted sheets, in device coordinates."""
    figure, axis = figures.new()
    rc = device.electrode_rc
    x0, x1 = _edges(device.l_x, device.x_ele_num, device.p_x)
    xs = np.linspace(x0, x1, device.x_ele_num + 1)
    if device.is_strip:
        centres = (xs[:-1] + xs[1:]) / 2
        for row, bounds in enumerate(rc["y_um"]):
            low, high = bounds
            axis.vlines(centres, low, high, color="0.55", lw=1.5)
            axis.hlines(np.linspace(low, high, rc["segments"] + 1), x0, x1, color="0.8", lw=0.5)
            for key, label, marker, colour in (
                ("readout_end", "Readout", "s", figures.ELECTRON),
                ("bias_end", "Bias", "+", figures.HOLE),
            ):
                if key not in rc:
                    continue
                y = low if rc[key] == "low" else high
                axis.plot(centres, np.full_like(centres, y), marker, color=colour,
                          mfc="none", markersize=8, label=label if row == 0 else None)
    else:
        nx, ny = rc["grid"]
        y0, y1 = _edges(device.l_y, device.y_ele_num, device.p_y)
        cells = np.zeros((ny, nx))
        if "contact" in rc:
            a, b, c, d = rc["contact"]
            cells[c:d + 1, a:b + 1] = 1
        else:
            for i, j in outside_opening(rc["grid"], (device.p_x, device.p_y), rc["opening_radius_um"]):
                cells[j, i] = 1
        axis.imshow(np.tile(cells, (device.y_ele_num, device.x_ele_num)), extent=(x0, x1, y0, y1),
                    origin="lower", interpolation="nearest", vmin=0, vmax=1, cmap="Blues", aspect="auto")
        axis.plot([], [], "s", color=matplotlib.colormaps["Blues"](1.), label="Metal contact")
        axis.vlines(xs, y0, y1, color="0.45", lw=0.6)
        axis.hlines(np.linspace(y0, y1, device.y_ele_num + 1), x0, x1, color="0.45", lw=0.6)
        if max(device.l_x, device.l_y) <= 2.5 * min(device.l_x, device.l_y):
            axis.set_aspect("equal", adjustable="box")
    if point is not None:
        x, y = point
        axis.plot(x, y, "*", color="black", mec="white", ms=13, label=f"Impulse ({x:g}, {y:g}) μm")
    elif scan:
        positions = scan_points(device)
        axis.plot(*positions.T, "o--", ms=3, color="black", label="Scan")
    axis.set(xlabel=figures.label("x", "um"), ylabel=figures.label("y", "um"),
             xlim=(-0.03 * device.l_x, 1.03 * device.l_x), ylim=(-0.03 * device.l_y, 1.03 * device.l_y))
    axis.legend(loc="upper left", bbox_to_anchor=(1, 1))
    return figures.save(figure, folder, "network_layout")


def layout(my_d, folder, *, point_um=None, sheet_ohm=None, scan_y_um=None):
    """Draw the physical layout of the resistive layer of a device into
    folder/network_layout.png and .pdf, and return the png path.

    my_d : the Detector, whose resistive layer has pads on a grid or strips on
        a row.
    folder : where the figure is written.
    point_um : the impulse point x, or x and y [um]. None for none.
    sheet_ohm : the sheet resistance [Ohm] the run is given in place of that
        of the device, as sheet_resistance takes it.
    scan_y_um : the y [um] of a scan along x, drawn as a dashed line. None for
        no scan.

    The device frame is [0, l_x] x [0, l_y] [um]. The RC cells are centred on
    it, as resistive_layer._along takes them. The read-out pads or strips are
    filled in their colours, the grounded contacts are hatched, and the sheet
    resistance, the coupling dielectric, the grid and the grounded contacts
    are noted in the side margin below the legend (no figure title, per
    `raser.supports.figures`).
    """
    if "electrode_rc" in my_d.device_dict:
        return _electrode_layout(my_d, folder, point_um, scan_y_um is not None)
    geometry = layout_geometry(my_d)
    layer = my_d.device_dict["resistive_layer"]
    is_grid = geometry["is_grid"]
    length_x, length_y = geometry["length_x"], geometry["length_y"]
    count_x, count_y = geometry["count_x"], geometry["count_y"]
    pitch_x, pitch_y = geometry["pitch_x"], geometry["pitch_y"]
    first_x, _ = geometry["x_bounds"]
    first_y, _ = geometry["y_bounds"]

    figure, axis = figures.new()
    ratio = max(length_x, length_y) / min(length_x, length_y)
    if ratio <= 2.5:
        axis.set_aspect("equal", adjustable="box")

    # the RC cells, light, and the frame of the device
    for number in range(count_x + 1):
        x_um = first_x + number * pitch_x
        axis.plot([x_um, x_um], [0.0, length_y], color="0.86", lw=0.4, zorder=0)
    for number in range(count_y + 1):
        y_um = first_y + number * pitch_y
        axis.plot([0.0, length_x], [y_um, y_um], color="0.86", lw=0.4, zorder=0)
    _rectangle(
        axis,
        0.0,
        length_x,
        0.0,
        length_y,
        fill=False,
        edgecolor="black",
        lw=1.2,
        zorder=1,
    )

    # the read-out pads or strips
    readouts = geometry["readouts"]
    colors = figures.series(len(readouts), ordered=False)
    for number, (name, (x0, x1, y0, y1)) in enumerate(readouts.items()):
        _rectangle(
            axis,
            x0,
            x1,
            y0,
            y1,
            facecolor=colors[number],
            edgecolor=colors[number],
            alpha=0.28,
            lw=1.4,
            zorder=2,
        )

    # the grounded contacts, hatched, once in the legend
    grounded = geometry["grounded"]
    grounded_labelled = False
    for rects in grounded.values():
        for x0, x1, y0, y1 in rects:
            _rectangle(
                axis,
                x0,
                x1,
                y0,
                y1,
                facecolor="0.9",
                edgecolor="0.35",
                hatch="///",
                lw=0.7,
                label=None if grounded_labelled else "Grounded",
                zorder=1.5,
            )
            grounded_labelled = True

    if point_um is not None:
        point = np.asarray(point_um, dtype=np.float64).reshape(-1)
        x_um = float(point[0])
        y_um = float(point[1]) if point.size > 1 else length_y / 2.0
        axis.plot(
            [x_um],
            [y_um],
            marker="*",
            markersize=12,
            color="black",
            markeredgecolor="white",
            markeredgewidth=0.8,
            linestyle="none",
            label=f"Impulse ({x_um:g}, {y_um:g}) μm",
            zorder=5,
        )
    if scan_y_um is not None:
        axis.axhline(
            float(scan_y_um),
            color="0.2",
            linestyle="--",
            lw=1.0,
            label="Midline scan",
            zorder=3,
        )

    ohm, source = sheet_resistance(my_d, sheet_ohm)
    if is_grid:
        grid_line = f"{count_x} × {count_y} RC ({pitch_x:g} × {pitch_y:g} μm)"
    else:
        grid_line = f"{count_x} RC strips ({pitch_x:g} μm)"
    if "coupling" in layer:
        thickness = float(layer["coupling"]["thickness"])
        permittivity = float(layer["coupling"]["permittivity"])
        per_area = VACUUM_PERMITTIVITY_F_M * permittivity / (thickness * 1e-6) * 1e6
        dielectric_line = (
            f"d = {thickness:g} μm, εr = {permittivity:g}\nC'' = {per_area:.4g} pF/mm²"
        )
    else:
        dielectric_line = "DC direct contact"
    if grounded:
        grounded_line = "Grounded: " + ", ".join(grounded)
    else:
        grounded_line = "No grounded contact\n(open boundary)"

    notes = "\n".join(
        [
            f"Size: {length_x:g} × {length_y:g} μm",
            grid_line,
            f"R_s = {ohm:g} Ω/sq ({source})",
            dielectric_line,
            grounded_line,
        ]
    )

    margin_x, margin_y = 0.02 * length_x, 0.02 * length_y
    axis.set_xlim(-margin_x, length_x + margin_x)
    axis.set_ylim(-margin_y, length_y + margin_y)
    axis.set_xlabel(figures.label("x", "um"))
    axis.set_ylabel(figures.label("y", "um"))
    handles, labels = axis.get_legend_handles_labels()
    if labels:
        axis.legend(loc="upper left", bbox_to_anchor=(1.02, 1.0), borderaxespad=0.0)
        notes_y = max(0.05, 0.96 - 0.12 * len(labels))
    else:
        notes_y = 1.0
    axis.text(
        1.03,
        notes_y,
        notes,
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=10,
    )
    _place_readout_labels(
        figure,
        axis,
        readouts,
        is_grid=is_grid,
        length_x=length_x,
        length_y=length_y,
        pitch_x=pitch_x,
        pitch_y=pitch_y,
        point_um=point_um,
        scan_y_um=scan_y_um,
    )
    return figures.save(figure, folder, "network_layout")


def _hint(line):
    name = line.split()[0]
    for starts, way, steps in HINTS:
        if name.startswith(starts):
            return f"{line} ; {way} {steps:g}"
    return line


def _schematic_size(circuit):
    """The RC nodes and the elements of `circuit`, and the RC-node limit of
    its schematic: MAX_SCHEMATIC_2D_NODES for a grid (one with `Rylayer_`
    resistors along y), MAX_SCHEMATIC_1D_NODES for a row."""
    # Only a 2D grid has resistors along y; a 1D coupled strip row uses
    # resistive_grid(n, 1) which emits Rxlayer_ without Rylayer_.
    is_grid = any(line.startswith("Rylayer_") for line in circuit.lines)
    node_limit = MAX_SCHEMATIC_2D_NODES if is_grid else MAX_SCHEMATIC_1D_NODES
    return len(circuit.sources), len(circuit.lines), node_limit


def schematic_drawn(circuit):
    """Whether `schematic` draws `circuit`: False when it has more RC nodes
    or elements than the schematic limits."""
    nodes, elements, node_limit = _schematic_size(circuit)
    return nodes <= node_limit and elements <= MAX_SCHEMATIC_ELEMENTS


def schematic(circuit, folder):
    """Draw the circuit of a device into folder/network_schematic.png, and
    return that path; None when the network is too large to draw.

    circuit : DeviceCircuit of a device with a resistive layer. All of its
        read-out outputs are labelled by their real names; the first two are
        used to choose the main path of the layout, and the elements of the
        layer are laid out in rows, with their couplings above and below.
    folder : where the figure is written.

    The drawing is skipped, with one INFO line, when the circuit has more than
    MAX_SCHEMATIC_1D_NODES RC nodes on a row, MAX_SCHEMATIC_2D_NODES on a grid
    (identified by `Rylayer_` resistors along y), or more than
    MAX_SCHEMATIC_ELEMENTS elements: the path search of the schematic grows
    exponentially with the loops of a grid and would stall.
    """
    if not circuit.outputs:
        raise ValueError(
            "The circuit of the network has no read-out: its schematic cannot be drawn"
        )
    if not schematic_drawn(circuit):
        nodes, elements, node_limit = _schematic_size(circuit)
        print(
            f"INFO: readout: skipping network_schematic.png ({nodes} RC nodes, "
            f"{elements} elements exceed schematic limit of {node_limit} nodes / "
            f"{MAX_SCHEMATIC_ELEMENTS} elements); see network_layout.png"
        )
        return None
    outputs = dict(circuit.outputs)
    path_ports = list(outputs.values())[:2]
    lines = [f".subckt network {' '.join(path_ports)}"]
    lines += [_hint(line) for line in circuit.lines]
    lines.append(".ends")
    path = Path(folder) / "network_schematic.png"
    for written in (path.parent, path):
        refuse_in_templates(written)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        cir_path = Path(directory) / "network.cir"
        cir_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        schematic_module.draw(cir_path, path, ports=outputs)
    return path


def device_schematic(device, circuit, folder):
    """Isolated electrodes have no shared signal path between their ports."""
    if "electrode_rc" not in device.device_dict or not schematic_drawn(circuit):
        return schematic(circuit, folder)
    figure, axis = figures.new()
    axis.set_aspect("equal")
    axis.axis("off")
    draw_electrode_rc(axis, next(iter(circuit.outputs)), circuit, device.electrode_rc)
    return figures.save(figure, folder, "network_schematic")


def draw_network_figures(folder, my_d, circuit, points_um, voltage, mode, sheet_ohm):
    """The layout, the sharing and the waveforms of a network run, and its
    schematic when the circuit is small enough. Returns the paths written."""
    folder = Path(folder)
    electrodes = list(circuit.outputs)
    written = [
        layout(
            my_d,
            folder,
            point_um=points_um[0] if mode == "point" else None,
            sheet_ohm=sheet_ohm,
            scan_y_um=float(my_d.l_y) / 2.0 if mode == "scan" else None,
        )
    ]
    if mode == "scan":
        written.append(sharing(points_um, voltage, electrodes, NETWORK_DT_S, folder))
        written.append(
            waveforms(voltage[len(points_um) // 2], electrodes, NETWORK_DT_S, folder)
        )
    else:
        written.append(waveforms(voltage[0], electrodes, NETWORK_DT_S, folder))
    drawn_schematic = device_schematic(my_d, circuit, folder)
    if drawn_schematic is not None:
        written.append(drawn_schematic)
    return written


def network_figures(mode, circuit):
    """The files under plots/ of a node of `mode` for `circuit`: the .png and
    .pdf of the layout, the waveforms and, in a scan, the sharing; and the
    schematic when the circuit is small enough to draw."""
    stems = ["network_layout", "network_waveforms"]
    if mode == "scan":
        stems.append("network_sharing")
    names = [f"{stem}{suffix}" for stem in stems for suffix in (".png", ".pdf")]
    if schematic_drawn(circuit):
        names.append("network_schematic.png")
    return names


def missing_figures(plots, mode, circuit):
    """The figures of `network_figures` that the folder `plots` lacks."""
    plots = Path(plots)
    return [
        name for name in network_figures(mode, circuit) if not (plots / name).is_file()
    ]


def network_complete(folder, mode, circuit):
    """Whether the node holds its file and every figure its mode draws."""
    folder = Path(folder)
    return (folder / "network.h5").is_file() and not missing_figures(
        folder / "plots", mode, circuit
    )


def recover_plots(plots_dir):
    """Undo what an interrupted `replace_plots` left next to `plots_dir`:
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


def replace_plots(plots_dir, my_d, circuit, points_um, voltage, mode, sheet_ohm):
    """Draw all figures into the staging folder `plots.part`, check that it
    holds every figure of `network_figures`, and only then swap it in for
    `plots_dir`. The old `plots_dir` is moved aside to `plots.old` and put
    back when the swap fails; a failed drawing or check leaves it as it was.
    What an interrupted swap left is recovered first (`recover_plots`)."""
    plots_dir = Path(plots_dir)
    staging = plots_dir.with_name(plots_dir.name + ".part")
    retired = plots_dir.with_name(plots_dir.name + ".old")
    recover_plots(plots_dir)
    written = draw_network_figures(
        staging, my_d, circuit, points_um, voltage, mode, sheet_ohm
    )
    missing = missing_figures(staging, mode, circuit)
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
