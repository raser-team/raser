"""Figures of a device as its file describes it, without solving the field."""

import ast
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import matplotlib.pyplot
import numpy as np
from matplotlib.colors import AsinhNorm
from matplotlib.patches import Circle, Patch, Rectangle
from matplotlib.ticker import LogFormatterMathtext
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from scipy.special import erf
from scipy.special import erfc

from raser.core.device.geometry import first_edge, layout_rows, physical_electrodes
from raser.supports import figures

# The functions a DEVSIM doping expression may call, on numpy arrays.
FUNCTIONS: dict[str, Callable[..., Any]] = {
    "step": lambda argument: np.where(np.asarray(argument) >= 0, 1.0, 0.0),
    "ifelse": lambda condition, when_true, when_false: np.where(
        np.asarray(condition, dtype=bool), when_true, when_false
    ),
    "exp": np.exp,
    "log": np.log,
    "sqrt": np.sqrt,
    "abs": np.abs,
    "erf": erf,
    "erfc": erfc,
    "min": np.minimum,
    "max": np.maximum,
    "pow": np.power,
}

# The binary operators of an expression, on numpy arrays.
OPERATORS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: np.add,
    ast.Sub: np.subtract,
    ast.Mult: np.multiply,
    ast.Div: np.true_divide,
    ast.Pow: np.power,
}

# The comparisons of an expression, on numpy arrays.
COMPARISONS: dict[type[ast.cmpop], Callable[[Any, Any], Any]] = {
    ast.Lt: np.less,
    ast.LtE: np.less_equal,
    ast.Gt: np.greater,
    ast.GtE: np.greater_equal,
    ast.Eq: np.equal,
    ast.NotEq: np.not_equal,
}


def _source(expression):
    """The Python source of a DEVSIM expression: && is and, || is or, ! is not
    (unless it starts !=), and ^ is **."""
    source = expression.replace("&&", " and ").replace("||", " or ")
    source = re.sub(r"!(?!=)", " not ", source)
    return source.replace("^", "**").strip()


def _is_lateral_2d(my_d):
    """Whether a two-dimensional device uses the lateral x-y plane (mesh.plugin)."""
    mesh = my_d.device_dict.get("mesh")
    return my_d.dimension == 2 and isinstance(mesh, dict) and bool(mesh.get("plugin", False))


def _require_finite_doping(values, variable, device_name):
    """Reject NaN or infinite doping values before plotting."""
    if not np.all(np.isfinite(values)):
        raise ValueError(f"{device_name}: {variable} doping values must be finite")


def _evaluate(tree, coordinates, expression):
    """The value of a parsed expression, over the arrays named after their
    coordinates. Only the names and functions DEVSIM doping takes are read."""
    if isinstance(tree, ast.Constant):
        if isinstance(tree.value, bool) or isinstance(tree.value, (int, float)):
            return tree.value
        raise ValueError(f"doping expression {expression!r}: unsupported constant {tree.value!r}")
    if isinstance(tree, ast.Name):
        if tree.id in coordinates:
            return coordinates[tree.id]
        raise ValueError(f"doping expression {expression!r}: unknown name {tree.id!r}")
    if isinstance(tree, ast.BinOp):
        operator = OPERATORS.get(type(tree.op))
        if operator is None:
            raise ValueError(f"doping expression {expression!r}: unsupported operator")
        return operator(
            _evaluate(tree.left, coordinates, expression),
            _evaluate(tree.right, coordinates, expression),
        )
    if isinstance(tree, ast.UnaryOp):
        operand = _evaluate(tree.operand, coordinates, expression)
        if isinstance(tree.op, ast.USub):
            return -operand
        if isinstance(tree.op, ast.UAdd):
            return +operand
        if isinstance(tree.op, ast.Not):
            return np.logical_not(operand)
        raise ValueError(f"doping expression {expression!r}: unsupported unary operator")
    if isinstance(tree, ast.BoolOp):
        values = [_evaluate(value, coordinates, expression) for value in tree.values]
        combine = np.logical_and if isinstance(tree.op, ast.And) else np.logical_or
        result = values[0]
        for value in values[1:]:
            result = combine(result, value)
        return result
    if isinstance(tree, ast.Compare):
        left = _evaluate(tree.left, coordinates, expression)
        result = True
        for cmp_op, comparator in zip(tree.ops, tree.comparators):
            right = _evaluate(comparator, coordinates, expression)
            comparison = COMPARISONS.get(type(cmp_op))
            if comparison is None:
                raise ValueError(f"doping expression {expression!r}: unsupported comparison")
            result = np.logical_and(result, comparison(left, right))
            left = right
        return result
    if isinstance(tree, ast.Call):
        if not isinstance(tree.func, ast.Name) or tree.func.id not in FUNCTIONS:
            name = getattr(tree.func, "id", ast.dump(tree.func))
            raise ValueError(f"doping expression {expression!r}: unknown function {name!r}")
        arguments = [_evaluate(argument, coordinates, expression) for argument in tree.args]
        return FUNCTIONS[tree.func.id](*arguments)
    raise ValueError(f"doping expression {expression!r}: unsupported syntax")


def doping_at(expression, x_cm, y_cm=0.0, z_cm=0.0):
    """The value of a DEVSIM doping expression [cm^-3] at coordinates [cm].

    x_cm : depth [cm], as DEVSIM counts it.
    y_cm : the first lateral coordinate [cm], along the geometric x of the
        device, its pitch p_x.
    z_cm : the second lateral coordinate [cm], along the pitch p_y.

    The three are broadcast against each other. The expression may use numbers,
    + - * /, ^ or pow(a, b), unary minus, the comparisons < > <= >= == !=, && and
    ||, ! as logical not, and the functions step, ifelse, exp, log, sqrt, abs,
    erf, erfc, min and max.
    """
    source = _source(expression)
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as error:
        raise ValueError(f"doping expression {expression!r} cannot be read: {error.msg}") from error
    x, y, z = (
        np.asarray(value, dtype=float)
        for value in np.broadcast_arrays(x_cm, y_cm, z_cm)
    )
    value = _evaluate(tree.body, {"x": x, "y": y, "z": z}, expression)
    return np.array(np.broadcast_to(value, x.shape), dtype=float)


def doping_expressions(my_d):
    """The (donors, acceptors) doping expressions [cm^-3] of a device.

    A device whose doping is not one expression pair has no such pair: one
    without "doping", or with "by_region" in it.
    """
    doping = my_d.device_dict.get("doping")
    if not isinstance(doping, dict) or "by_region" in doping:
        raise ValueError(f"{my_d.det_name}: its doping is not one expression pair")
    donors = doping["Donors"]
    acceptors = doping["Acceptors"]
    if "Donors_ir" in doping:
        donors = f"{donors}+({doping['Donors_ir']})"
    if "Acceptors_ir" in doping:
        acceptors = f"{acceptors}+({doping['Acceptors_ir']})"
    return donors, acceptors


def strip_bands_um(my_d):
    """The (start, end) [um] across the device of each read-out strip that the
    device file places.

    Resistive strips span cells of the centred RC array. Otherwise each strip is the
    "yl" to "yh" of the "2D_mesh" contact named in "read_out_contact". A
    device whose file gives neither, its mesh read from a TDR file or built by
    a gmsh script, does not place its strips: ValueError.
    """
    resistive_layer = my_d.device_dict.get("resistive_layer")
    strips = resistive_layer.get("strips") if isinstance(resistive_layer, dict) else None
    if strips:
        return [electrode.extent_x for electrode in physical_electrodes(my_d)]
    mesh_section = my_d.device_dict.get("mesh")
    mesh_2d = mesh_section.get("2D_mesh") if isinstance(mesh_section, dict) else None
    contacts = {
        contact["name"]: contact
        for contact in (mesh_2d.get("contact", []) if isinstance(mesh_2d, dict) else [])
    }
    names = [contact["name"] for contact in my_d.device_dict.get("read_out_contact", [])]
    if not names or any(
        name not in contacts
        or contacts[name].get("yl") is None
        or contacts[name].get("yh") is None
        for name in names
    ):
        raise ValueError(
            f"{my_d.det_name}: its read-out electrodes have no lateral extent in the "
            "device file, so geometry.png does not place the strips"
        )
    return [
        (contacts[name]["yl"] / 1e-4, contacts[name]["yh"] / 1e-4) for name in names
    ]


def doping_profile(my_d, points=4000):
    """The (depth [um], donors [cm^-3], acceptors [cm^-3]) along the depth at
    y = z = 0, on `points` samples from 0 to l_z.
    """
    donors_expression, acceptors_expression = doping_expressions(my_d)
    depth_um = np.linspace(0.0, my_d.l_z, points)
    x_cm = depth_um * 1e-4
    donors = doping_at(donors_expression, x_cm)
    acceptors = doping_at(acceptors_expression, x_cm)
    return depth_um, donors, acceptors


def doping_section(my_d, depths=800, across=600, start_um=0.0, end_um=None):
    """The (vertical [um], horizontal [um], net doping [cm^-3]) of one pitch,
    net = donors - acceptors.

    Standard 2D/3D devices cut depth (to trench bottom if defined, else l_z) against lateral x (0..p_x),
    at z = p_y / 2 in 3D and z = 0 in 2D. Lateral 2D devices (mesh.plugin) cut
    y (start_um..p_y) against x (0..p_x) at z = 0.
    """
    donors_expression, acceptors_expression = doping_expressions(my_d)
    lateral = _is_lateral_2d(my_d)
    if end_um is None:
        end_um = my_d.p_y if lateral else my_d.l_z
        if my_d.dimension == 3:
            end_um = my_d.device_dict.get("trench_depth_um", end_um)
    vertical_um = np.linspace(start_um, end_um, depths)
    horizontal_um = np.linspace(0.0, my_d.p_x, across)
    z_cm = my_d.p_y / 2 * 1e-4 if my_d.dimension == 3 else 0.0
    x_cm = horizontal_um[None, :] * 1e-4 if lateral else vertical_um[:, None] * 1e-4
    y_cm = vertical_um[:, None] * 1e-4 if lateral else horizontal_um[None, :] * 1e-4
    net = doping_at(donors_expression, x_cm, y_cm, z_cm) - doping_at(
        acceptors_expression, x_cm, y_cm, z_cm
    )
    return vertical_um, horizontal_um, net


_SUBSTRATE = "#e3ebf2"
_BACK = "#c75d23"
_INK = "#233e54"
_COLUMN_KEYS = (
    "column_radius_um", "readout_column_x_um", "readout_column_y_um", "ground_columns_um"
)


def _window(my_d):
    """Return local width, height, contact footprints, and a plan caption (lengths in µm)."""
    data = my_d.device_dict
    lx, ly = my_d.l_x, my_d.l_y
    px, py = my_d.p_x, my_d.p_y
    nx, ny = my_d.x_ele_num, my_d.y_ele_num
    readout = figures.ELECTRON
    back = Rectangle((0, 0), lx, ly, facecolor=_BACK, label="Backplane / bias contact")

    if my_d.electrodes == "pad":
        front = Rectangle((0, 0), lx, ly, facecolor=readout, label="Readout electrode")
        if my_d.metal_layers:
            for side, patch in (("front", front), ("back", back)):
                for layer in my_d.metal_layers[side][:1]:
                    w, h, _ = layer.size
                    x, y, _ = layer.centre
                    patch.set_bounds(x - w / 2, y - h / 2, w, h)
        contacts = (data.get("mesh") or {}).get("2D_mesh", {}).get("contact", [])
        if any(
            c["name"] == data["read_out_contact"][0]["name"]
            and c.get("xl") is not None and np.isclose(c["xl"] * 1e4, my_d.l_z)
            for c in contacts
        ):
            front.set_label(back.get_label())
            back.set_label("Readout electrode")
            front.set_facecolor(_BACK)
            back.set_facecolor(readout)
        return lx, ly, [front], back, f"{my_d.material}  ·  {lx:g} µm wide  ·  {my_d.l_z:g} µm thick"

    if all(key in data for key in _COLUMN_KEYS):
        radius, x, y, ground = (data[key] for key in _COLUMN_KEYS)
        columns = [Circle((x, y), radius, facecolor=readout)]
        columns.extend(Circle(point, radius, facecolor=_BACK) for point in ground)
        return lx, ly, columns, None, f"Column radius {radius:g} µm  ·  {len(ground)} ground columns"

    layer = data.get("resistive_layer") or {}
    if my_d.is_strip:
        bands = sorted(strip_bands_um(my_d))
        count = len(bands)
        width = lx
        if count == 1 and not layer and nx > 1:
            count = nx
            shown = min(count, 6)
            if count > shown:
                width = shown * px
            edge = first_edge(width, px, shown)
            start, end = bands[0]
            bands = [(edge + start + i * px, edge + end + i * px) for i in range(shown)]
        elif count > 6:
            # Cut in the gaps between physical strips, independent of the RC pitch.
            first = (count - 6) // 2
            stop = first + 6
            left = (bands[first - 1][1] + bands[first][0]) / 2 if first else 0
            right = (bands[stop - 1][1] + bands[stop][0]) / 2
            width = right - left
            bands = [(a - left, b - left) for a, b in bands[first:stop]]
        height = min(width, py)
        pads = []
        for a, b in bands:
            low, high = max(0, a), min(width, b)
            if low > high:
                raise ValueError(f"{my_d.det_name}: strip {a:g}..{b:g} µm outside the window")
            pads.append(Rectangle((low, 0), high - low, height, facecolor=readout))
        pitch = "RC pitch" if layer else "pitch"
        detail = f"{count} strips  ·  {pitch} {px:g} µm  ·  length {py / 1000:g} mm"
    elif "pads" in layer:
        width, height = lx, ly
        pads = [
            Rectangle((e.extent_x[0], e.extent_y[0]), np.ptp(e.extent_x), np.ptp(e.extent_y),
                      facecolor=readout)
            for e in physical_electrodes(my_d)
        ]
        detail = f"{len(pads)} pads  ·  RC pitch {px:g} × {py:g} µm"
    else:
        width = 6 * px if nx > 6 else lx
        height = 6 * py if ny > 6 else ly
        w = data.get("e_width_x", data.get("window_um", px))
        h = data.get("e_width_y", data.get("window_um", py))
        x0 = first_edge(width, px, min(nx, 6)) + (px - w) / 2
        y0 = first_edge(height, py, min(ny, 6)) + (py - h) / 2
        pads = []
        for i in range(min(nx, 6)):
            for j in range(min(ny, 6)):
                x, y = x0 + i * px, y0 + j * py
                a, b = max(0, x), max(0, y)
                pads.append(Rectangle(
                    (a, b), min(x + w, width) - a, min(y + h, height) - b,
                    facecolor=readout, edgecolor="white", linewidth=0.7,
                ))
        kind = "pixels" if "e_width_x" in data or "window_um" in data else "pitch cells"
        detail = f"{nx} × {ny} {kind}  ·  pitch {px:g} × {py:g} µm"
    back.set_bounds(0, 0, width, height)
    return width, height, pads, back, detail


def _volume(axis, width, height, depth, contacts, back):
    """Orthographic view from the front and right, with depth increasing downwards."""
    axis.set_proj_type("ortho")
    axis.view_init(elev=27, azim=-56)
    axis.set_box_aspect((width, height, depth), zoom=0.84 if depth > width else 0.94)
    axis.set(xlim=(0, width), ylim=(0, height), zlim=(depth, 0))
    axis.grid(False)
    for coord, name, size in zip(
        (axis.xaxis, axis.yaxis, axis.zaxis), "xyz", (width, height, depth)
    ):
        coord.pane.set_visible(False)
        coord.set_ticks([])
        coord.set_label_text(f"{name} = {size:g} µm", fontsize=10)
        coord.labelpad = -10
    corners = np.array([[0, 0], [width, 0], [width, height], [0, height]])
    top = np.column_stack((corners, np.zeros(4)))
    bottom = top + [0, 0, depth]
    faces = [top] + [
        [top[i], top[i + 1], bottom[i + 1], bottom[i]] for i in (0, 1)
    ]
    axis.add_collection3d(Poly3DCollection(
        faces, facecolors=[_SUBSTRATE, "#cedbe6", "#afc3d4"],
        edgecolors=_INK, linewidths=0.7, alpha=0.35 if back is None else 1,
    ))
    if back is not None:
        # The opaque front and right faces hide any inset bottom contact.
        x, y = back.get_corners()[:3].T
        if y[0] == 0:
            axis.plot(x[:2], y[:2], depth, color=back.get_facecolor(), linewidth=3)
        if x[1] == width:
            axis.plot(x[1:], y[1:], depth, color=back.get_facecolor(), linewidth=3)
        axis.add_collection3d(Poly3DCollection(
            [np.column_stack((p.get_corners(), np.zeros(4))) for p in contacts],
            facecolors=[p.get_facecolor() for p in contacts], edgecolors="white", linewidths=0.5,
        ))
    else:
        angle = np.linspace(0, 2 * np.pi, 65)
        for circle in contacts:
            x, y = circle.center
            xs = np.clip(x + circle.radius * np.cos(angle), 0, width)
            ys = np.clip(y + circle.radius * np.sin(angle), 0, height)
            axis.plot_surface(*np.broadcast_arrays(xs, ys, [[0], [depth]]),
                              color=circle.get_facecolor(), rstride=1, cstride=1)
            axis.add_collection3d(Poly3DCollection(
                [np.column_stack((xs, ys, np.zeros_like(xs)))], facecolor=circle.get_facecolor()
            ))


def _row_plan(axis, my_d, rows, width, height):
    """Whole die in mm with the true footprint of the 3D view in the first row."""
    cx = my_d.l_x / 2000
    axis.set(xlim=(0, 2 * cx), ylim=(0, my_d.l_y / 1000),
             xlabel=figures.label("x", "mm"), ylabel=figures.label("y", "mm"))
    for row in rows:
        low, high = np.array(row.y_um) / 1000
        span = row.readout_strips * my_d.p_x / 1000
        axis.add_patch(Rectangle(
            (cx - span / 2, low), span, high - low, facecolor="#c5dff2",
            edgecolor=figures.ELECTRON, linewidth=1.4,
        ))
        axis.text(cx, low + 0.72 * (high - low),
                  f"{row.name}   ·   {row.readout_strips} strips   ·   {high - low:.1f} mm",
                  ha="center", va="center", color=_INK, weight="medium")
    cy = np.mean(rows[0].y_um) / 1000
    axis.add_patch(Rectangle(
        (cx - width / 2000, cy - height / 2000), width / 1000, height / 1000,
        facecolor="white", edgecolor="#ae1444", linewidth=2, zorder=4,
    ))
    axis.plot(cx, cy, marker="s", markersize=10, markeredgewidth=1.5,
              markerfacecolor="none", markeredgecolor="#ae1444", zorder=4)
    axis.annotate("3D slice", (cx, cy), xytext=(cx * 1.48, cy * 0.58),
                  color="#ae1444", weight="bold", ha="center", va="center",
                  arrowprops={"arrowstyle": "-", "color": "#ae1444", "lw": 1.4})
    return f"{len(rows)} rows  ·  $p_x$ = {my_d.p_x:g} µm  ·  nominal spans"


def geometry(my_d, folder):
    """Draw the true-scale 3D window and a cross-section or top view."""
    width, height, contacts, back, detail = _window(my_d)
    rows = layout_rows(my_d)
    depth = my_d.l_z
    matplotlib.rcParams.update(figures.STYLE)
    figure = matplotlib.pyplot.figure(figsize=(11, 5.9))
    volume = figure.add_axes((0.035, 0.15, 0.43, 0.69), projection="3d", computed_zorder=False)
    _volume(volume, width, height, depth, contacts, back)
    plan = figure.add_axes((0.555, 0.205, 0.39, 0.585), aspect="equal", facecolor=_SUBSTRATE)
    plan.set(xlim=(0, width), ylim=(0, height),
             xlabel=figures.label("x", "um"), ylabel=figures.label("y", "um"))
    if rows:
        heading = "Full die  /  top view"
        detail = _row_plan(plan, my_d, rows, width, height)
    elif my_d.electrodes == "pad" or (
        my_d.is_pixel and my_d.read_ele_num == 1 and back is not None
        and not {"e_width_x", "e_width_y", "window_um"}.intersection(my_d.device_dict)
    ):
        heading = "Pixel  /  cross-section" if my_d.is_pixel else "Pad  /  cross-section"
        plan.set(ylim=(depth, 0), ylabel=figures.label("z", "um"), yticks=[0, depth])
        plan.yaxis.set_major_formatter("{x:g}")
        plan.tick_params(axis="y", labelsize=9, length=0)
        plan.get_yticklabels()[0].set_verticalalignment("bottom")
        plan.get_yticklabels()[1].set_verticalalignment("top")
        plan.set_xticks([0, width / 2, width])
        plan.xaxis.set_major_formatter("{x:g}")
        offsets = (-18, 18) if depth > width / 3 else (18, -48)
        for z, patch, offset in zip((0, depth), (contacts[0], back), offsets):
            color = patch.get_facecolor()
            label = patch.get_label() or "Readout side"
            x = patch.get_x() + patch.get_width() / 2
            plan.plot([patch.get_x(), patch.get_x() + patch.get_width()], [z, z],
                      lw=3, color=color, clip_on=False, zorder=3, solid_capstyle="butt")
            plan.annotate(label, (x, z), xytext=(0, offset), textcoords="offset points",
                          ha="center", va="center", color=color, weight="medium")
    else:
        heading = "Top view"
        for patch in contacts:
            plan.add_patch(patch)
        if width < my_d.l_x or height < my_d.l_y:
            for coord, span in ((plan.xaxis, width), (plan.yaxis, height)):
                coord.set_ticks(np.linspace(0, span, 4))
                coord.set_major_formatter("{x:g}")
                coord.labelpad = 11
        for edge in (-0.05, 1.05):
            if width < my_d.l_x:
                plan.text(edge, 0.5, "⋯", transform=plan.transAxes, ha="center", va="center",
                          fontsize=19, color=_INK)
            if height < my_d.l_y:
                plan.text(0.5, edge, "⋮", transform=plan.transAxes, ha="center", va="center",
                          fontsize=19, color=_INK)
    figure.suptitle(my_d.det_name, fontsize=16, weight="bold", color=_INK, y=0.99)
    for x, title, caption in (
        (0.25, f"3D view  /  {my_d.material}", f"{width:g} × {height:g} × {depth:g} µm"),
        (0.75, heading, detail),
    ):
        figure.text(x, 0.90, title, ha="center", color=_INK, fontsize=12, weight="bold")
        figure.text(x, 0.855, caption, ha="center", color=_INK, fontsize=10)
    figure.legend(handles=[
        Patch(facecolor=figures.ELECTRON, label="Readout electrode"),
        Patch(facecolor=_SUBSTRATE, edgecolor="#afc3d4", label="Substrate / inter-electrode gap"),
        Patch(facecolor=_BACK, label="Backplane / bias contact"),
    ], loc="lower center", ncols=3, borderaxespad=1.1)
    return figures.save(figure, folder, "geometry")


NET_DOPING_LABEL = r"Net doping $N_D - N_A$ [$\mathrm{cm}^{-3}$]"


def _concentration_range(values):
    """Choose plotting limits in cm^-3 without letting Gaussian tails set the scale."""
    maximum = float(np.max(values))
    effective = values >= 1e10 if maximum >= 1e10 else values > 0
    return float(np.min(values, where=effective, initial=maximum)), maximum


def plot_doping_profile(axis, depth_um, donors, acceptors):
    """Plot unmodified concentrations [cm^-3], clipping zeros at the viewport."""
    axis.plot(depth_um, donors, color=figures.ELECTRON, label="Donors")
    axis.plot(depth_um, acceptors, color=figures.HOLE, label="Acceptors")
    low, high = _concentration_range(np.concatenate((donors, acceptors)))
    if high > 0:
        axis.set_yscale("log", nonpositive="clip")
        upper = 10 * high if low == high else 10 ** (np.ceil(np.log10(high)) + 0.5)
        axis.set_ylim(10 ** (np.floor(np.log10(low)) - 1), upper)
        axis.legend()
    else:
        axis.text(0.5, 0.65, "No doping", ha="center", transform=axis.transAxes)
    axis.set_xlabel(figures.label("Depth", "um"))
    axis.set_ylabel(figures.label("Doping", "cm-3"))


def net_doping_norm(net):
    """Symmetric asinh colour scale for signed concentrations [cm^-3]."""
    low, high = _concentration_range(np.abs(net))
    width = 10 ** (np.floor(np.log10(low)) - 1) if low else 1.0
    limit = 10 ** np.ceil(np.log10(high)) if high else 1.0
    return AsinhNorm(linear_width=width, vmin=-limit, vmax=limit)


def net_doping_colorbar(figure, axis, image):
    """Label zero and up to three decades per sign, clear of the linear core."""
    norm = image.norm
    first = round(np.log10(norm.linear_width)) + 1
    last = round(np.log10(norm.vmax))
    exponents = np.linspace(first, last, min(3, last - first + 1)).round()
    positive = 10.0**exponents
    ticks = np.r_[-positive[::-1], 0, positive]
    figure.colorbar(
        image, ax=axis, ticks=ticks, format=LogFormatterMathtext(), label=NET_DOPING_LABEL
    )
    if not positive.size:
        axis.text(0.5, 0.65, "Zero net doping", transform=axis.transAxes, ha="center")
    return ticks


def front_implant_limit(depth_um, net):
    """Return the lower edge [µm] of a front detail view, or None.

    Compare signed doping in the front half to the central bulk, ignoring
    the back contact. Use physical distances even on graded meshes.
    """
    depth = np.asarray(depth_um)
    front, thickness = depth.min(), np.ptp(depth)
    if not thickness:
        return None
    fraction = (depth - front) / thickness
    bulk = net[(fraction >= 0.35) & (fraction <= 0.65)]
    if not bulk.size:
        return None
    reference = np.median(bulk)
    different = np.abs(net - reference) > 0.1 * abs(reference)
    if different.ndim == 2:
        different = different.any(axis=1)
    features = fraction[different & (fraction < 0.5)]
    if not features.size or features.max() >= 0.15:
        return None
    # Include the first bulk sample and leave context below the transition.
    edge = fraction[fraction > features.max()].min()
    if edge > 0.15:
        return None
    return float(front + 1.5 * edge * thickness)


def doping(my_d, folder):
    """Draw a depth profile or the signed net concentration over one pitch."""
    if my_d.dimension == 1:
        depth_um, donors, acceptors = doping_profile(my_d)
        _require_finite_doping(donors, "Donors", my_d.det_name)
        _require_finite_doping(acceptors, "Acceptors", my_d.det_name)
        figure, axis = figures.new()
        plot_doping_profile(axis, depth_um, donors, acceptors)
        axis.set_title(my_d.det_name)
        return figures.save(figure, folder, "doping")

    vertical_um, horizontal_um, net = doping_section(my_d)
    _require_finite_doping(net, "NetDoping", my_d.det_name)
    lateral = _is_lateral_2d(my_d)
    end = None if lateral else front_implant_limit(vertical_um, net)
    norm = net_doping_norm(net)
    if end is None:
        figure, axis = figures.new()
        panels = axis
    else:
        figure, panels = figures.new(1, 2)
        axis, detail = panels
        depth, across, implants = doping_section(my_d, end_um=end)
        _require_finite_doping(implants, "NetDoping", my_d.det_name)
        norm = net_doping_norm(np.concatenate((net, implants)))
        detail.pcolormesh(across, depth, implants, cmap="RdBu_r", norm=norm, shading="auto", rasterized=True)
        detail.set(xlim=(0, my_d.p_x), ylim=(end, 0), title="Front implants",
                   xlabel=figures.label("x", "um"), ylabel=figures.label("Depth", "um"))
    mesh = axis.pcolormesh(
        horizontal_um, vertical_um, net, cmap="RdBu_r", norm=norm,
        shading="auto", rasterized=True
    )
    axis.set_xlim(0.0, my_d.p_x)
    if lateral:
        axis.set_aspect("equal")
        axis.set_ylim(0.0, my_d.p_y)
        axis.set_xlabel(figures.label("x", "um"))
        axis.set_ylabel(figures.label("y", "um"))
    else:
        axis.set_ylim(vertical_um[-1], 0.0)
        axis.set_xlabel(figures.label("x", "um"))
        axis.set_ylabel(figures.label("Depth", "um"))
    axis.set_title(my_d.det_name)
    net_doping_colorbar(figure, panels, mesh)
    return figures.save(figure, folder, "doping")


def figure_names(my_d) -> tuple[str, ...]:
    """The figures `device --draw` draws of a device: its geometry, and its
    doping when the device file gives one expression pair that changes over
    the profile or the section drawn. A device without such a pair (no
    "doping", or "by_region" in it) or with one doping everywhere has no
    doping.png.
    """
    doping_dict = my_d.device_dict.get("doping")
    if not isinstance(doping_dict, dict) or "by_region" in doping_dict:
        return ("geometry",)
    if my_d.dimension == 1:
        _, donors, acceptors = doping_profile(my_d)
        changes = np.ptp(donors) or np.ptp(acceptors)
    else:
        changes = np.ptp(doping_section(my_d)[2])
    return ("geometry", "doping") if changes else ("geometry",)


def draw_inputs(my_d) -> dict[str, Any]:
    """Canonical inputs that uniquely identify a `device --draw` node."""
    names = figure_names(my_d)
    mesh = my_d.device_dict.get("mesh")
    mesh_2d = mesh.get("2D_mesh") if isinstance(mesh, dict) else None
    contacts = []
    if isinstance(mesh_2d, dict):
        contacts = [
            {key: contact[key] for key in ("name", "xl", "yl", "yh") if key in contact}
            for contact in mesh_2d.get("contact", ())
        ]
    return {
        "kind": "device_draw",
        "geometry_version": 2,
        "doping_layout": "front_implants",
        "material": my_d.device_dict.get("material"),
        "rows": (my_d.device_dict.get("layout") or {}).get("rows"),
        **{
            key: my_d.device_dict[key]
            for key in (*_COLUMN_KEYS, "trench_depth_um", "metal_layers", "e_width_x", "e_width_y", "window_um")
            if key in my_d.device_dict
        },
        "det_name": my_d.det_name,
        "dimension": my_d.dimension,
        "electrodes": my_d.electrodes,
        "l_x": my_d.l_x,
        "l_y": my_d.l_y,
        "l_z": my_d.l_z,
        "p_x": my_d.p_x,
        "p_y": my_d.p_y,
        "read_ele_num": my_d.read_ele_num,
        "x_ele_num": my_d.x_ele_num,
        "y_ele_num": my_d.y_ele_num,
        "read_out_contact": my_d.device_dict.get("read_out_contact"),
        "resistive_layer": my_d.device_dict.get("resistive_layer"),
        "lateral_2d": _is_lateral_2d(my_d),
        "mesh_2d_contacts": contacts,
        "doping": my_d.device_dict.get("doping"),
        # Names a node that holds no doping.png apart from one that does.
        **({} if "doping" in names else {"figures": list(names)}),
    }


def draw(my_d, folder: str | Path) -> list[Path]:
    """Draw the figures `figure_names` gives of `my_d` into `folder`, returning their png paths."""
    destination = Path(folder)
    drawers = {"geometry": geometry, "doping": doping}
    return [drawers[name](my_d, destination) for name in figure_names(my_d)]
