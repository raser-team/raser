"""Figures of a device as its file describes it, without solving the field."""

import ast
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import matplotlib.colors
import matplotlib.patches
import matplotlib.pyplot
import numpy as np
from mpl_toolkits.mplot3d import Axes3D
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from scipy.special import erf
from scipy.special import erfc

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

    With "resistive_layer" "strips", each strip runs from its first cell
    times p_x to one past its last cell times p_x. Otherwise each strip is the
    "yl" to "yh" of the "2D_mesh" contact named in "read_out_contact". A
    device whose file gives neither, its mesh read from a TDR file or built by
    a gmsh script, does not place its strips: ValueError.
    """
    resistive_layer = my_d.device_dict.get("resistive_layer")
    strips = resistive_layer.get("strips") if isinstance(resistive_layer, dict) else None
    if strips:
        return [
            (float(first * my_d.p_x), float((last + 1) * my_d.p_x))
            for first, last in strips.values()
        ]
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

    Standard 2D/3D devices cut depth (start_um..l_z) against lateral x (0..p_x),
    at z = p_y / 2 in 3D and z = 0 in 2D. Lateral 2D devices (mesh.plugin) cut
    y (start_um..p_y) against x (0..p_x) at z = 0.
    """
    donors_expression, acceptors_expression = doping_expressions(my_d)
    lateral = _is_lateral_2d(my_d)
    vertical_um = np.linspace(
        start_um, (my_d.p_y if lateral else my_d.l_z) if end_um is None else end_um, depths
    )
    horizontal_um = np.linspace(0.0, my_d.p_x, across)
    z_cm = my_d.p_y / 2 * 1e-4 if my_d.dimension == 3 else 0.0
    x_cm = horizontal_um[None, :] * 1e-4 if lateral else vertical_um[:, None] * 1e-4
    y_cm = vertical_um[:, None] * 1e-4 if lateral else horizontal_um[None, :] * 1e-4
    net = doping_at(donors_expression, x_cm, y_cm, z_cm) - doping_at(
        acceptors_expression, x_cm, y_cm, z_cm
    )
    return vertical_um, horizontal_um, net


def _outer_geometry(my_d, folder):
    """Revolve the planar half-section for the drawing only."""
    s = my_d.outer_edge_section
    center = s["p_stop_center_um"]
    half = s["p_stop_width_um"] / 2
    radius = s["cut_edge_um"]
    silicon = s["nominal_silicon_thickness_um"]
    box = s["buried_oxide_thickness_um"]
    support = s["support_wafer_thickness_um"]
    depth = silicon + box + support
    ink = "#233e54"
    bands = [
        ("Opening", "#f7fcff", (0, s["optical_opening_radius_um"])),
        ("Bias ring", figures.ELECTRON, s["bias_ring_contact_um"]),
        ("JTE", "#41afbd", (s["gain_half_width_um"], s["jte_outer_um"])),
        ("p-stop", "#c34252", (center - half, center + half)),
        ("Guard implant", "#f6c471", s["guard_ring_implant_um"]),
        ("Guard contact", "#b65a1a", s["guard_ring_contact_um"]),
        ("Channel stop", "#674d87", s["channel_stop_implant_um"]),
    ]
    matplotlib.rcParams.update(figures.STYLE)
    fig = matplotlib.pyplot.figure(figsize=(12, 6.6))
    volume = fig.add_axes((0.015, 0.18, 0.47, 0.67), projection="3d", computed_zorder=False)
    plan = fig.add_axes((0.55, 0.26, 0.40, 0.54), aspect="equal")
    assert isinstance(volume, Axes3D)
    volume.set_proj_type("ortho")
    volume.view_init(elev=34, azim=-56)
    volume.set_box_aspect((2 * radius, 2 * radius, depth), zoom=1.15)
    volume.set(xlim=(-radius, radius), ylim=(-radius, radius), zlim=(depth, 0))
    volume.set_axis_off()
    theta = np.linspace(0, 2 * np.pi, 257)
    circle = np.column_stack((np.cos(theta), np.sin(theta)))
    for top, bottom, color in [(silicon + box, depth, "#a9bed1"), (silicon, silicon + box, "#f7fcff"),
                               (0, silicon, "#557992")]:
        volume.plot_surface(*np.broadcast_arrays(*(radius * circle.T), [[top], [bottom]]),
                            color=color, rstride=1, cstride=1, linewidth=0, antialiased=False)
    handles = []
    for label, color, (lo, hi) in [("", "#e3ebf2", (0, radius)), *bands]:
        xy = np.vstack((hi * circle, lo * circle[::-1])) if lo else hi * circle
        volume.add_collection3d(Poly3DCollection(
            [np.column_stack((xy, np.zeros(len(xy))))], facecolor=color, edgecolor="none"
        ))
        plan.add_patch(matplotlib.patches.Wedge((0, 0), hi, 0, 360, width=hi - lo, facecolor=color))
        if label:
            handles.append(matplotlib.patches.Patch(
                facecolor=color, edgecolor=ink if lo == 0 else "none", label=f"{label}  {lo:g}–{hi:g}"
            ))
    plan.add_patch(matplotlib.patches.Circle((0, 0), radius, fill=False, edgecolor=ink, linewidth=1.2))
    handles.append(matplotlib.patches.Patch(facecolor="none", edgecolor=ink, label=f"Cut edge  {radius:g}"))
    plan.text(0, 0, "Optical\nopening", ha="center", va="center", color=ink, weight="bold")
    ticks = np.linspace(-radius, radius, 5)
    plan.set(xlim=(-radius, radius), ylim=(-radius, radius), xticks=ticks, yticks=ticks,
             xlabel="x [µm]", ylabel="y [µm]")
    fig.suptitle(my_d.det_name, fontsize=16, weight="bold", color=ink)
    for x, title, caption in (
        (0.25, "3D view  /  Si", f"{silicon:g} µm Si  ·  {box:g} µm BOX  ·  {support:g} µm support"),
        (0.75, "Top view  /  radial schematic", f"Mask radii in µm  ·  {my_d.l_z:g} µm active depth"),
    ):
        fig.text(x, 0.89, title, ha="center", color=ink, fontsize=12, weight="bold")
        fig.text(x, 0.845, caption, ha="center", color=ink, fontsize=10)
    fig.legend(handles=handles, loc="lower center", ncols=4, borderaxespad=1.2)
    return figures.save(fig, folder, "geometry")



def _regional_doping(my_d):
    """Sample the HEMT directly below the gate center on the DEVSIM x,y axes."""
    mesh = my_d.mesh["2D_mesh"]
    gate = next(c for c in mesh["contact"] if c["name"] == "gate")
    x = (gate["xl"] + gate["xh"]) / 2
    for region in sorted(mesh["region"], key=lambda r: r.get("yl", 0)):
        if region["material"] == "air":
            continue
        name = region["region"]
        if not region["xl"] <= x <= region["xh"]:
            raise ValueError(f"{name} does not cover the gate center")
        spec = my_d.doping["by_region"][name]
        y = np.linspace(region["yl"], region["yh"], 400)
        net = np.zeros_like(y)
        for key, sign in (("Donors", 1), ("Acceptors", -1)):
            for expression in (spec[key], spec.get(key + "_ir", "0")):
                net += sign * doping_at(expression, x, y)
        _require_finite_doping(net, name, my_d.det_name)
        yield name, x * 1e4, y * 1e4, net


def _hemt_doping(my_d, folder):
    barrier, buffer = _regional_doping(my_d)
    junction = barrier[2][-1]
    if junction != buffer[2][0]:
        raise ValueError("AlGaN and GaN must meet at one interface")
    depth = np.concatenate((barrier[2], buffer[2])) * 1e3
    net = np.concatenate((barrier[3], buffer[3]))
    fig, (profile, detail) = figures.new(columns=2)
    fig.set_size_inches(11, 4.7)
    fig.suptitle(my_d.det_name, weight="bold", color="#233e54", fontsize=15)
    for axis, stop, title in (
        (profile, depth[-1], f"Gate center   ·   x = {barrier[1]:g} µm"),
        (detail, min(4e3 * junction, depth[-1]), "AlGaN / GaN heterojunction"),
    ):
        axis.axvline(junction * 1e3, color="#b65a1a", ls="--", lw=1.2)
        axis.plot(depth, net, color=figures.ELECTRON, lw=2.2)
        axis.set(xlim=(depth[0], stop), xlabel="Depth [nm]", ylabel="Net doping [cm⁻³]", title=title)
        axis.margins(y=0.15)
        axis.grid(axis="y", alpha=0.2)
    detail.text(0.125, 0.30, "AlGaN", ha="center", transform=detail.transAxes)
    detail.text(0.63, 0.75, "GaN", ha="center", transform=detail.transAxes)
    detail.annotate(f"{junction * 1e3:g} nm", (junction * 1e3, 0.52),
                    xycoords=("data", "axes fraction"), xytext=(8, 0), textcoords="offset points",
                    color="#b65a1a", va="center", weight="bold")
    inset = profile.inset_axes((0.13, 0.19, 0.80, 0.54), facecolor="#f2f6fa")
    inset.set(xticks=[], yticks=[])
    inset.margins(x=0.15, y=0.26)
    for spine in inset.spines.values():
        spine.set_visible(False)
    for c in my_d.mesh["2D_mesh"]["contact"]:
        if c["material"] != "metal":
            continue
        x1, x2, y1, y2 = (c[key] * 1e4 for key in ("xl", "xh", "yl", "yh"))
        inset.plot([x1, x2], [y1, y2], color="#b65a1a", lw=4, solid_capstyle="butt")
        inset.annotate(c["name"].title(), ((x1 + x2) / 2, y1), xytext=(0, 7),
                       textcoords="offset points", ha="center", fontsize=9)
    inset.invert_yaxis()
    channel = next(r for r in my_d.mesh["2D_mesh"]["region"] if r["region"] == buffer[0])
    inset.plot([channel["xl"] * 1e4, channel["xh"] * 1e4], [junction, junction],
               color=figures.ELECTRON, lw=1, ls="--")
    inset.axvline(barrier[1], ymin=0.18, ymax=0.81, color="#607589", lw=1, ls=":")
    inset.text(0.5, 0.08, "GaN   ·   contact cross-section", ha="center", transform=inset.transAxes,
               fontsize=9, backgroundcolor="#f2f6fa")
    return figures.save(fig, folder, "doping")


def _section_doping(my_d, folder):
    z, r, net = doping_section(my_d, across=1501)
    _require_finite_doping(net, "NetDoping", my_d.det_name)
    layers = [("Full half-section", r, z, net), ("Front implants", r, z[z <= 3], net[z <= 3])]
    fig, axes = figures.new(rows=len(layers))
    fig.set_size_inches(11, 6)
    limit = float(np.max(np.abs(net)))
    norm = matplotlib.colors.AsinhNorm(linear_width=1e12, vmin=-limit, vmax=limit)
    for axis, (name, x, y, net) in zip(axes, layers, strict=True):
        mesh = axis.pcolormesh(x, y, net, shading="auto", cmap="RdBu_r", norm=norm, rasterized=True)
        axis.set(xlim=(x[0], x[-1]), ylim=(y[-1], y[0]), ylabel="Depth (µm)", title=name)
    fig.suptitle(my_d.det_name)
    axes[-1].set_xlabel("Distance from pad center (µm)")
    fig.colorbar(mesh, ax=axes, label="Net doping (cm⁻³)")
    return figures.save(fig, folder, "doping")



def geometry(my_d, folder):
    """Draw the outline of a device and its read-out electrodes from above, in
    the x-y plane, into folder/geometry.png, and return that path.

    my_d : Detector of the device.
    folder : where the figure is written.

    A strip device shows the first six strips as bands across the whole y,
    where strip_bands_um places them; a
    pixel device the first six by six pixels; a pad device its whole face.
    """
    if "outer_edge_section" in my_d.device_dict:
        return _outer_geometry(my_d, folder)
    bands = strip_bands_um(my_d) if my_d.is_strip else None
    figure, axis = figures.new()
    if my_d.is_strip:
        assert bands is not None
        if len(bands) == 1:
            # One read-out electrode stands for every strip, one per pitch.
            start, end = bands[0]
            bands = [
                (start + number * my_d.p_x, end + number * my_d.p_x)
                for number in range(min(6, my_d.read_ele_num))
            ]
        bands = bands[:6]
        for start, end in bands:
            axis.add_patch(
                matplotlib.patches.Rectangle(
                    (start, 0.0),
                    end - start,
                    my_d.l_y,
                    facecolor=figures.ELECTRON,
                    alpha=0.3,
                    edgecolor="none",
                )
            )
        width = np.ceil(max(end for _, end in bands) / my_d.p_x - 1e-9) * my_d.p_x
        height = my_d.l_y
        title = my_d.det_name
        note = f"{my_d.read_ele_num} strips, pitch {my_d.p_x} um"
    elif my_d.is_pixel:
        shown_x = min(6, my_d.x_ele_num)
        shown_y = min(6, my_d.y_ele_num)
        for column in range(shown_x):
            for row in range(shown_y):
                axis.add_patch(
                    matplotlib.patches.Rectangle(
                        (column * my_d.p_x, row * my_d.p_y),
                        my_d.p_x,
                        my_d.p_y,
                        facecolor=figures.ELECTRON,
                        alpha=0.3,
                        edgecolor="black",
                        linewidth=0.6,
                    )
                )
        width, height = shown_x * my_d.p_x, shown_y * my_d.p_y
        title = my_d.det_name
        note = (
            f"{my_d.x_ele_num} x {my_d.y_ele_num} pixels, "
            f"pitch {my_d.p_x} x {my_d.p_y} um"
        )
    else:
        axis.add_patch(
            matplotlib.patches.Rectangle(
                (0.0, 0.0),
                my_d.l_x,
                my_d.l_y,
                facecolor=figures.ELECTRON,
                alpha=0.3,
                edgecolor="black",
                linewidth=0.8,
            )
        )
        width, height = my_d.l_x, my_d.l_y
        title = my_d.det_name
        note = f"one pad, {my_d.l_x} x {my_d.l_y} um"
    axis.add_patch(
        matplotlib.patches.Rectangle(
            (0.0, 0.0), width, height, fill=False, edgecolor="black", linewidth=1.2
        )
    )
    axis.set_xlim(0.0, width)
    axis.set_ylim(0.0, height)
    if not my_d.is_strip:
        # A strip runs the length of the device, hundreds of pitches long.
        axis.set_aspect("equal")
    axis.set_xlabel(figures.label("x", "um"))
    axis.set_ylabel(figures.label("y", "um"))
    axis.set_title(title)
    figures.in_frame_note(axis, note)
    return figures.save(figure, folder, "geometry")


def doping(my_d, folder):
    """Draw the doping of a device into folder/doping.png, and return that path.

    my_d : Detector of the device.
    folder : where the figure is written.

    A one-dimensional device is drawn as the donors and acceptors [cm^-3]
    against the depth [um] on a log doping axis; a two- or three-dimensional
    one as sign(net) log10|net| of a section through one pitch, x, the lateral
    coordinate of the device across the pitch, against the depth on a linear
    depth axis.
    """
    if "by_region" in my_d.device_dict["doping"]:
        return _hemt_doping(my_d, folder)
    if "outer_edge_section" in my_d.device_dict:
        return _section_doping(my_d, folder)
    if my_d.dimension == 1:
        depth_um, donors, acceptors = doping_profile(my_d)
        _require_finite_doping(donors, "Donors", my_d.det_name)
        _require_finite_doping(acceptors, "Acceptors", my_d.det_name)
        figure, axis = figures.new()
        axis.semilogy(depth_um, np.maximum(donors, 1.0), color=figures.ELECTRON, label="Donors")
        axis.semilogy(depth_um, np.maximum(acceptors, 1.0), color=figures.HOLE, label="Acceptors")
        axis.set_xlabel(figures.label("Depth", "um"))
        axis.set_ylabel(figures.label("Doping", "cm-3"))
        axis.set_title(my_d.det_name)
        axis.legend()
        return figures.save(figure, folder, "doping")

    vertical_um, horizontal_um, net = doping_section(my_d)
    _require_finite_doping(net, "NetDoping", my_d.det_name)
    signed = np.sign(net) * np.log10(np.maximum(np.abs(net), 1.0))
    figure, axis = figures.new()
    limit = float(np.abs(signed).max())
    mesh = axis.pcolormesh(
        horizontal_um, vertical_um, signed, cmap="RdBu_r", vmin=-limit, vmax=limit, shading="auto"
    )
    axis.set_xlim(0.0, my_d.p_x)
    if _is_lateral_2d(my_d):
        axis.set_aspect("equal")
        axis.set_ylim(0.0, my_d.p_y)
        axis.set_xlabel(figures.label("x", "um"))
        axis.set_ylabel(figures.label("y", "um"))
    else:
        axis.set_ylim(my_d.l_z, 0.0)
        axis.set_xlabel(figures.label("x", "um"))
        axis.set_ylabel(figures.label("Depth", "um"))
    axis.set_title(my_d.det_name)
    figure.colorbar(mesh, ax=axis).set_label("sign(N_D - N_A) log10|N_D - N_A|")
    return figures.save(figure, folder, "doping")


def draw_inputs(my_d) -> dict[str, Any]:
    """Canonical inputs that uniquely identify a `device --draw` node."""
    mesh = my_d.device_dict.get("mesh")
    mesh_2d = mesh.get("2D_mesh") if isinstance(mesh, dict) else None
    contacts = []
    if isinstance(mesh_2d, dict):
        contacts = [
            {key: contact[key] for key in ("name", "yl", "yh") if key in contact}
            for contact in mesh_2d.get("contact", ())
        ]
    return {
        "kind": "device_draw",
        **({"direct_edep": True} if my_d.direct_edep else {}),
        **({"view": "concentric", "outer_edge_section": my_d.outer_edge_section} if "outer_edge_section" in my_d.device_dict else {}),
        **({"view": "gate_depth", "regions": my_d.mesh["2D_mesh"]["region"],
            "contacts": my_d.mesh["2D_mesh"]["contact"]} if "by_region" in my_d.device_dict.get("doping", {}) else {}),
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
    }


def draw(my_d, folder: str | Path) -> list[Path]:
    """Draw the geometry and the doping of `my_d` into `folder`, returning the available PNG paths."""
    destination = Path(folder)
    paths = [geometry(my_d, destination)]
    if not my_d.direct_edep:
        paths.append(doping(my_d, destination))
    return paths
