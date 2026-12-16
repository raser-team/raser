"""Render field node assets without a device, live solver or current configuration."""

import os
import pickle
import re
import tempfile
import warnings
from collections import Counter
from pathlib import Path

import matplotlib
import numpy as np

from raser.supports import figures
from raser.supports.paths import refuse_in_templates

from . import circuit_draw, devsim_draw, hemt_plots, mesh_draw
from .assets import field_pickle_path, voltage_label
from .solved import NODE_RECORD, record_of, trapping_record_at


def _hemt_transport(folder, record):
    return any(
        isinstance(source.get("read", {}).get("keys", {}).get("hemt_physics"), dict)
        for source in (record, record.get("inputs", {}))
    ) or any(path.is_file() for path in folder.glob("HEMT_TRANSPORT_*.csv"))


def is_saved_field(folder):
    """Recognise field directories even when a required asset is missing."""
    if not folder.is_dir():
        return False
    if folder.parent.parts[-2:] in (("field", "nodes"), ("field", "points")):
        return True
    record = record_of(folder)
    prefixes = (
        "Potential_",
        "NetDoping_",
        "Conductive_",
        "TrappingRate_",
        "Electrons_",
        "Holes_",
    )
    return (
        record.get("stage") == "field"
        or "solved" in record
        or _hemt_transport(folder, record)
        or (folder / "mesh.pkl").is_file()
        or any(
            path.is_file() and path.name.startswith(prefixes)
            for path in folder.glob("*_*V.pkl")
        )
    )


def _load(file, axes):
    with file.open("rb") as stream:
        data = pickle.load(stream)
    points = np.asarray(data["points"], dtype=float)
    values = np.asarray(data["values"], dtype=float)
    dimension = len(axes)
    shape = (len(values), dimension) if dimension > 1 else (len(values),)
    if (
        data["metadata"]["dimension"] != dimension
        or points.shape != shape
        or values.ndim != 1
        or not values.size
        or not np.isfinite(points).all()
        or not np.isfinite(values).all()
    ):
        raise ValueError(f"{file}: expected one finite value per point on axes {axes}")
    return points, values, data


def _elements(data, file):
    if data["metadata"]["dimension"] == 3:
        return data["elements"]
    metadata = data["metadata"]
    if "triangles" in metadata:
        return metadata["triangles"]
    if "plot_triangles" not in metadata:
        raise ValueError(f"{file}: missing mesh triangles for plotting")
    return metadata["plot_triangles"]


def _line_field(points, values, metadata, imported):
    """Signed V/cm (or cm⁻¹ for weighting), at the original sample positions."""
    if "profile" in metadata:
        profile = metadata["profile"]
        x = np.asarray(profile["points_cm"], dtype=float)
        field = np.asarray(profile["field"], dtype=float)
        if (
            x.ndim != 1
            or not x.size
            or field.shape != x.shape
            or not np.isfinite(x).all()
            or not np.isfinite(field).all()
        ):
            raise ValueError("expected one finite field sample per 1D profile position")
        return x, field, profile["undepleted_um"]
    if imported:
        raise ValueError(
            "the imported potential lacks the original TCAD electric field"
        )
    # Earlier DEVSIM solutions saved the endpoint potentials of each edge.
    # Shared interface nodes can occur twice and do not form an edge.
    spacing = np.diff(points)
    edges = spacing > 0
    if not edges.any() or (spacing < 0).any():
        raise ValueError("expected ordered 1D potential samples with nonzero depth")
    return (
        (points[1:] + points[:-1])[edges] / 2,
        -np.diff(values)[edges] / spacing[edges],
        (),
    )


def _depth_boundaries(axes, points, doping_points, doping, electrode=None):
    if "z" not in axes:
        return []
    _, start, end, along = devsim_draw.profile_positions(axes, points, electrode)[0]
    return devsim_draw.boundaries_on_line(
        doping_points, doping, axes, start, end, along
    )


def _rates(folder, bias, axes):
    n, p = [
        _load(field_pickle_path(folder, "TrappingRate_" + carrier, bias), axes)
        for carrier in ("n", "p")
    ]
    if not np.array_equal(n[0], p[0]):
        raise ValueError(f"{folder}: trapping grids differ at {bias} V")
    return n[0], n[1], p[1], n[2]


def draw_bias(
    folder, bias, axes, output, *, contact=None, imported=False, trapping=True
):
    """Read one bias after its files close, also used during a solve or import."""
    weighting = contact is not None
    source = folder / "weightingfield" / contact if weighting else folder
    file = field_pickle_path(source, "Potential", bias)
    points, potential, data = _load(file, axes)
    metadata = data["metadata"]
    doping_points, doping, _ = _load(
        field_pickle_path(folder, "NetDoping", bias if imported else 0), axes
    )
    suffix = (
        (re.sub(r"[^a-z0-9_]", "_", contact.lower()), (bias, "V"))
        if weighting
        else ((bias, "V"),)
    )
    potential_name = "weighting_potential" if weighting else "potential"
    field_name = "weighting_field" if weighting else "electric_field"
    potential_label = (
        "Weighting potential" if weighting else figures.label("Potential", "V")
    )
    field_label = (
        figures.label("Weighting field", "cm-1")
        if weighting
        else figures.label("Electric field", "kV/cm")
    )
    factor = 1 if weighting else 1e-3
    if len(axes) == 1:
        x, field, intervals = _line_field(points, potential, metadata, imported)
        if not weighting and "profile" not in metadata:
            warnings.warn(
                f"{source}: no saved undepleted intervals at {bias} V, omitting shading",
                stacklevel=2,
            )
        boundaries = devsim_draw.doping_boundaries(
            devsim_draw._um(doping_points), doping
        )
        devsim_draw.draw_profile(
            devsim_draw._um(points),
            [(potential, figures.TOTAL, None)],
            potential_label,
            output,
            potential_name,
            *suffix,
            boundaries=boundaries,
        )
        devsim_draw.draw_profile(
            devsim_draw._um(x),
            [(field * factor, figures.TOTAL, None)],
            field_label,
            output,
            field_name,
            *suffix,
            boundaries=boundaries,
            undepleted=intervals,
        )
    else:
        electrode = metadata.get("electrode_cm")
        if weighting and electrode is None:
            warnings.warn(
                f"{source}: no electrode coordinates at {bias} V, omitting weighting plots",
                stacklevel=2,
            )
            return
        elements = _elements(data, file)
        boundaries = _depth_boundaries(axes, points, doping_points, doping, electrode)
        strength = devsim_draw.field_strength_at_nodes(points, elements, potential)
        devsim_draw.draw_field_map(
            points,
            elements,
            potential,
            axes,
            potential_label,
            output,
            potential_name,
            *suffix,
            electrode=electrode,
            boundaries=boundaries,
            strength=strength,
        )
        devsim_draw.draw_field_map(
            points,
            elements,
            strength * factor,
            axes,
            field_label,
            output,
            field_name,
            *suffix,
            electrode=electrode,
            boundaries=boundaries,
            strength=strength,
        )

    if not trapping or weighting:
        return
    nodes, electrons, holes, rates = _rates(folder, bias, axes)
    if not (electrons.any() or holes.any()):
        return
    curves = [
        (electrons, figures.ELECTRON, "electrons"),
        (holes, figures.HOLE, "holes"),
    ]
    args = (figures.label("Trapping rate", "s-1"), output, "trapping_rate", (bias, "V"))
    if len(axes) == 1:
        devsim_draw.draw_profile(
            devsim_draw._um(nodes), curves, *args, log=True, boundaries=boundaries
        )
    else:
        # In 3D only the potential merges shared nodes of the same material.
        cells = rates["elements"] if len(axes) == 3 else elements
        devsim_draw.draw_depth_profiles(
            nodes, cells, curves, axes, *args, log=True, boundaries=boundaries
        )


def _centre(folder, bias, axes, imported):
    """Potential and electric field profiles, each on its own abscissa in µm."""
    file = field_pickle_path(folder, "Potential", bias)
    points, values, data = _load(file, axes)
    if len(axes) == 1:
        x, field, _ = _line_field(points, values, data["metadata"], imported)
        return (devsim_draw._um(points), values), (devsim_draw._um(x), field * 1e-3)
    cells = _elements(data, file)
    strength = devsim_draw.field_strength_at_nodes(points, cells, values)
    _, start, end, along = devsim_draw.profile_positions(axes, points)[0]
    return tuple(
        devsim_draw._along_line(points, cells, quantity, axes, start, end, along)
        for quantity in (values, strength * 1e-3)
    )


def _imported(record):
    return "trapping" in record or bool(
        record.get("inputs", {}).get("settings", {}).get("imported")
    )


def draw_by_bias(folder, output, record, *, staged_bias=None):
    """Overlay only recorded potentials, including a pending TCAD import."""
    folder, output = Path(folder), Path(output)
    biases = sorted(record["solved"]["potential"], key=lambda v: (abs(v), v))
    if not np.isfinite(biases).all() or len({voltage_label(b) for b in biases}) != len(
        biases
    ):
        raise ValueError(f"{folder}: expected distinct finite solved biases")
    if len(biases) < 2:
        return
    axes = tuple(record["axes"])
    along = "z" if "z" in axes else "x"
    profiles = []
    rates = []
    colors = matplotlib.colormaps["viridis"](np.linspace(0.06, 0.78, len(biases)))
    for bias, color in zip(biases, colors, strict=True):
        source = output if bias == staged_bias else folder
        label = f"{voltage_label(bias)} V"
        profiles.append((*_centre(source, bias, axes, _imported(record)), color, label))
        if len(axes) == 1 and _has_trapping(record, source, bias):
            x, n, p, _ = _rates(source, bias, axes)
            rates.append((devsim_draw._um(x), n, p, color, label))

    for index, (name, ylabel) in enumerate(
        (
            ("potential", figures.label("Potential", "V")),
            ("electric_field", figures.label("Electric field", "kV/cm")),
        )
    ):
        fig, axis = figures.new()
        fig.set_size_inches(8, 4)
        shown = []
        for potential, field, color, label in profiles:
            x, values = (potential, field)[index]
            axis.plot(x, values, color=color, label=label)
            shown.append(values)
        limits = devsim_draw.value_limits(np.concatenate(shown))
        if limits is not None:
            axis.set_ylim(*limits)
        axis.set(xlabel=devsim_draw._axis_label(along), ylabel=ylabel)
        axis.legend(
            loc="center left", bbox_to_anchor=(1, 0.5), ncols=(len(biases) + 11) // 12
        )
        figures.save(fig, output / "plots", name + "_by_bias")

    if any(n.any() or p.any() for _, n, p, _, _ in rates):
        fig, panels = figures.new(1, 2)
        for index, title in enumerate(("Electrons", "Holes")):
            axis = panels[index]
            for x, n, p, color, label in rates:
                axis.plot(x, (n, p)[index], color=color, label=label)
            axis.set(
                title=title,
                xlabel=devsim_draw._axis_label(along),
                ylabel=figures.label("Trapping rate", "s-1"),
            )
            if any((n, p)[index].any() for _, n, p, _, _ in rates):
                axis.set_yscale("log")
        panels[1].legend(
            loc="center left", bbox_to_anchor=(1, 0.5), ncols=(len(rates) + 11) // 12
        )
        figures.save(fig, output / "plots", "trapping_rate_by_bias")


def _has_trapping(record, folder, bias):
    entry = trapping_record_at(record, bias, folder / NODE_RECORD)
    if entry is None or entry["available"]:
        return True
    for carrier in ("n", "p"):
        path = field_pickle_path(folder, "TrappingRate_" + carrier, bias)
        if path.exists():
            raise ValueError(f"{path} conflicts with the absent trapping record")
    return False


def _weighting_contacts(folder, biases):
    if not biases:
        return []
    root = folder / "weightingfield"
    contacts = sorted(path for path in root.iterdir() if path.is_dir())
    if not contacts:
        raise FileNotFoundError(f"{root}: no saved weighting electrodes")
    for bias in biases:
        for contact in contacts:
            file = field_pickle_path(contact, "Potential", bias)
            if not file.is_file():
                raise FileNotFoundError(f"{file}: missing weighting potential")
    return contacts


def _redraw_fields(folder, output, record):
    axes = tuple(record["axes"])
    biases = record["solved"]["potential"]
    if not biases:
        raise ValueError(f"{folder}: no solved potential")
    imported = _imported(record)
    weighting = record["solved"].get("weighting", [])
    contacts = _weighting_contacts(folder, weighting)
    for bias in biases:
        draw_bias(
            folder,
            bias,
            axes,
            output,
            imported=imported,
            trapping=_has_trapping(record, folder, bias),
        )
    draw_by_bias(folder, output, record)
    for name in ("iv.csv", "cv.csv"):
        if (folder / name).is_file():
            devsim_draw.draw_curve(folder / name, output)
    circuits = sorted((folder / "plots").glob("device_circuit_*V_*.json"))
    counts = Counter(file.stem.rsplit("_", 1)[0] for file in circuits)
    # Keep the selected circuit when more than one fingerprint shares a bias.
    # With just one record, even deleted convenience links can be recreated.
    for file in circuits:
        circuit_draw.render_saved(file, output / "plots")
        stem = file.stem.rsplit("_", 1)[0]
        for suffix in (".png", ".pdf"):
            link = file.with_name(stem + suffix)
            target = file.with_suffix(suffix).name
            selected = (
                link.readlink().name == target
                if link.is_symlink()
                else counts[stem] == 1
            )
            if selected and (output / "plots" / target).is_file():
                (output / "plots" / link.name).symlink_to(target)
    if imported:
        return
    for bias in weighting:
        for contact in contacts:
            draw_bias(folder, bias, axes, output, contact=contact.name)
    if (folder / "mesh.pkl").is_file():
        mesh_draw.draw_saved(folder / "mesh.pkl", output / "plots")
    else:
        file = field_pickle_path(folder, "NetDoping", 0)
        points, net, data = _load(file, axes)
        if len(axes) == 1:
            warnings.warn(
                f"{folder}: no separate donor and acceptor data, plotting net doping only",
                stacklevel=2,
            )
            edges = np.flatnonzero(np.diff(points) > 0)
            elements = np.column_stack((edges, edges + 1))
            points = points[:, None]
        else:
            elements = _elements(data, file)
        mesh = {
            "points": devsim_draw._um(points),
            "net": net,
            "elements": elements,
            "axes": axes,
            "dimension": len(axes),
        }
        name = record.get("read", {}).get("attributes", {}).get("det_name", folder.name)
        mesh_draw.mesh_figures(mesh, output / "plots", name)


def redraw(folder, plot_dir=None):
    """Render a trusted node into a private directory before replacing figures."""
    # Keep one node throughout the render even if a point link is republished.
    folder = Path(folder).resolve()
    record = record_of(folder)
    if record.get("stage", "field") != "field" or record.get("state", "done") != "done":
        raise ValueError(f"{folder}: expected a completed field node")
    hemt = _hemt_transport(folder, record)
    if not hemt:
        if not (folder / NODE_RECORD).is_file():
            raise FileNotFoundError(f"{folder / NODE_RECORD}: missing field record")
        if not isinstance(record.get("axes"), list) or not isinstance(
            record.get("solved"), dict
        ):
            raise ValueError(
                f"{folder / NODE_RECORD}: expected field axes and solved biases"
            )
    destination = (
        Path(plot_dir) if plot_dir is not None else folder if hemt else folder / "plots"
    )
    refuse_in_templates(destination)
    # Stage on the destination filesystem. A failed read must leave no new directory.
    parent = next(p for p in (destination, *destination.parents) if p.is_dir())
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        output = Path(tmp)
        if hemt:
            hemt_plots.plot_transport(folder, output=output / "plots")
        else:
            _redraw_fields(folder, output, record)
        files = sorted((output / "plots").iterdir())
        for file in files:
            refuse_in_templates(destination / file.name)
        destination.mkdir(parents=True, exist_ok=True)
        for file in files:
            os.replace(file, destination / file.name)
        if not hemt and len(record["axes"]) == 1:
            # A one-dimensional node has no mesh figure: one an earlier version drew goes.
            for suffix in (".png", ".pdf"):
                (destination / f"mesh{suffix}").unlink(missing_ok=True)
    return destination
