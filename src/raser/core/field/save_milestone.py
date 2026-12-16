'''
@File       : save_milestone.py
@Date       : 2024
@Author     : Sen Zhao
@version    : 1.0
'''

import json
import os
import pickle
import re

import devsim
import numpy as np

from .assets import field_pickle_path
from .assets import bias_file_name
from .assets import written_whole
from . import devsim_draw
from .conductive import conductive
from .conductive import undepleted_bulk
from .conductive import undepleted_intervals
from .conductive import undepleted_layer_of_mesh
from .solved import NODE_RECORD, record_of
from raser.supports import figures
from raser.supports.output import create_path

def _depth_um(x_cm):
    """Positions [cm] of the field solver in um, the unit of the depth axis."""
    return np.asarray(x_cm) * 1e-2 / figures.UNIT["um"]


def _electric_field_kv_per_cm(field):
    """Electric field [V/cm] in kV/cm."""
    return np.asarray(field) * 1e2 / figures.UNIT["kV/cm"]


def _region_elements(device, region, offset, dimension):
    """The simplices (triangles, tetrahedra) of a region as (M, dimension + 1) node
    indices into the nodes collected over the regions, `offset` of which precede it."""
    elements = np.array(devsim.get_element_node_list(device=device, region=region), dtype=int)
    if elements.ndim != 2 or elements.shape[1] != dimension + 1:
        raise ValueError(
            f"region {region} has elements of shape {elements.shape}, not simplices of dimension {dimension}")
    return elements + offset


def _shared_nodes(points, elements, materials, values):
    """The nodes, tetrahedra and values of a potential collected region by
    region, with the copies that regions of one material keep of a shared
    point made one node: the field recovered there then averages the cells
    on both sides, as inside a region. Regions of different materials, such
    as silicon and its oxide, keep their own copies."""
    key = np.column_stack([materials, points])
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    order = np.argsort(first)
    rows = first[order]
    renumber = np.empty_like(order)
    renumber[order] = np.arange(len(order))
    renumber = renumber[inverse.ravel()]
    # A solved interface holds the copies equal to the Newton tolerance only:
    # all copies of one point, not each against the first, lie within it.
    highest = np.full(len(rows), -np.inf)
    lowest = np.full(len(rows), np.inf)
    np.maximum.at(highest, renumber, values)
    np.minimum.at(lowest, renumber, values)
    differ = float(np.max(highest - lowest, initial=0.0))
    if not differ <= 1e-9 * max(1.0, float(np.max(np.abs(values), initial=0.0))):
        raise ValueError(
            f"regions of one material store potentials {differ:.3g} V apart at a shared node"
        )
    return points[rows], renumber[elements], values[rows]


def _electrode_points(device, contact_name, dimension, is_flip=False):
    """The positions [cm] of the nodes of an electrode, in the order of the
    collected coordinates, from whichever regions hold it."""
    names = ("x", "y", "z")[:dimension]
    points = []
    for region in devsim.get_region_list(device=device, contact=contact_name):
        nodes = np.unique(np.array(
            devsim.get_element_node_list(device=device, region=region, contact=contact_name), dtype=int))
        coordinates = np.column_stack([
            np.array(devsim.get_node_model_values(device=device, region=region, name=name)) for name in names])
        points.append(coordinates[nodes])
    if not points or not sum(len(part) for part in points):
        raise ValueError(f"electrode {contact_name} has no nodes")
    points = np.concatenate(points)
    return points[:, ::-1] if is_flip else points


def _depth_boundaries(axes, points, doping_points, doping, electrode=None):
    """Depths [um] of the boundaries inside the device on the depth profile of
    a mesh `points` (cm), found in the net doping `doping` at `doping_points`;
    none for a mesh without a depth."""
    if "z" not in axes:
        return []
    _, start, end, along = devsim_draw.profile_positions(axes, points, electrode)[0]
    return devsim_draw.boundaries_on_line(doping_points, doping, axes, start, end, along)


def _stored_doping_boundaries(field_path, axes, points, electrode):
    """The boundaries of a weighting field, solved with a constant doping:
    from the net doping stored at 0 V in the field folder."""
    with open(field_pickle_path(field_path, "NetDoping", 0), "rb") as file:
        doping = pickle.load(file)
    return _depth_boundaries(axes, points, np.asarray(doping["points"]), doping["values"], electrode)


def _axes_required(axes):
    if axes is None:
        raise ValueError("axes is missing: the figures of a 2D or 3D field need the mesh_axes of the device")


def conductive_of_region(device, region):
    """Which nodes of a solved region are conductive at its bias, 1.0 or 0.0 each,
    judged with the mobilities the solve used there."""

    def values(name):
        return devsim.get_node_model_values(device=device, region=region, name=name)

    return conductive(
        values("Electrons"), values("Holes"), values("NetDoping"),
        values("ElectronLowFieldMobility"), values("HoleLowFieldMobility"),
    ).astype(float)


# The conductors and air hold no semiconductor field, whatever case the file
# spells their material in.
_TCAD_SKIP_MATERIALS = ("aluminum", "tungsten", "air")
_SKIP_MATERIALS = ("aluminum", "air")


def _is_skipped_material(material, materials):
    return material.lower() in materials


def _semiconductor_regions(device, materials):
    """The regions of `device` whose material is not in `materials`."""
    return [
        region
        for region in devsim.get_region_list(device=device)
        if not _is_skipped_material(devsim.get_material(device=device, region=region), materials)
    ]


def tcad_semiconductor_regions(device):
    """Bulk regions of an imported TCAD device that hold semiconductor fields."""
    regions = []
    for region in _semiconductor_regions(device, _TCAD_SKIP_MATERIALS):
        if "DopingConcentration" not in devsim.get_node_model_list(device=device, region=region):
            continue  # a region of an imported field without carriers, such as an oxide
        regions.append(region)
    return regions


def _require_regions(regions, dimension, weighting=False):
    """Refuse to save a field whose regions were all filtered out: an empty
    concatenation would fail deeper, where the cause is no longer visible."""
    if regions:
        return
    what = "weighting field" if weighting else "field"
    raise ValueError(
        f"the {dimension}-dimensional {what} has no semiconductor region to save: "
        'every region was filtered out as a conductor, "air" or a region without carriers'
    )


def _region_trapping_rates(region, expected_nodes, trapping_rates):
    if region not in trapping_rates:
        raise ValueError(f"missing TCAD trapping rates for semiconductor region {region}")
    rate_n, rate_p = trapping_rates[region]
    rate_n = np.asarray(rate_n, dtype=float)
    rate_p = np.asarray(rate_p, dtype=float)
    if len(rate_n) != expected_nodes or len(rate_p) != expected_nodes:
        raise ValueError(
            f"TCAD trapping rate length mismatch in region {region}: "
            f"expected {expected_nodes}, got ({len(rate_n)}, {len(rate_p)})"
        )
    return rate_n, rate_p


def milestone_save_1D(device, v, path, is_tcad, trapping_rates=None):
    if is_tcad:
        U = "ElectrostaticPotential"
        E = "ElectricField_0"
        Doping = "DopingConcentration"
        e = "eDensity"
        h = "hDensity"
        geometry_scale = 1e-4  # TCAD uses um
        regions = tcad_semiconductor_regions(device)
    else:
        U = "Potential"
        E = "ElectricField"
        Doping = "NetDoping"
        e = "Electrons"
        h = "Holes"
        trap_n = "TrappingRate_n"
        trap_p = "TrappingRate_p"
        geometry_scale = 1  # Devsim uses cm
        regions = [
            region
            for region in devsim.get_region_list(device=device)
            if not _is_skipped_material(
                devsim.get_material(device=device, region=region), _SKIP_MATERIALS
            )
        ]

    _require_regions(regions, 1)
    save_trapping = (not is_tcad) or (trapping_rates is not None)
    x_nodes: list[float] = []
    potential_values: list[float] = []
    doping_values: list[float] = []
    electron_values: list[float] = []
    hole_values: list[float] = []
    electron_rates: list[float] = []
    hole_rates: list[float] = []
    conductive_values: list[float] = []
    mobility_n: list[float] = []
    mobility_p: list[float] = []

    for region in regions:
        region_x = devsim.get_node_model_values(device=device, region=region, name="x")
        x_nodes.extend(region_x)
        potential_values.extend(devsim.get_node_model_values(device=device, region=region, name=U))
        doping_values.extend(devsim.get_node_model_values(device=device, region=region, name=Doping))
        electron_values.extend(devsim.get_node_model_values(device=device, region=region, name=e))
        hole_values.extend(devsim.get_node_model_values(device=device, region=region, name=h))
        if is_tcad:
            if trapping_rates is not None:
                rate_n, rate_p = _region_trapping_rates(region, len(region_x), trapping_rates)
                electron_rates.extend(rate_n)
                hole_rates.extend(rate_p)
        else:
            electron_rates.extend(devsim.get_node_model_values(device=device, region=region, name=trap_n))
            hole_rates.extend(devsim.get_node_model_values(device=device, region=region, name=trap_p))
            conductive_values.extend(conductive_of_region(device, region))
            mobility_n.extend(devsim.get_node_model_values(device=device, region=region, name="ElectronLowFieldMobility"))
            mobility_p.extend(devsim.get_node_model_values(device=device, region=region, name="HoleLowFieldMobility"))
            permittivity = float(devsim.get_parameter(device=device, region=region, name="Permittivity"))

    x = geometry_scale * np.array(x_nodes)  # get x-node values
    Potential = np.array(potential_values)  # get the potential data
    NetDoping = np.array(doping_values)
    Electrons = np.array(electron_values)
    Holes = np.array(hole_values)
    if save_trapping:
        TrappingRate_n = np.array(electron_rates, dtype=float)
        TrappingRate_p = np.array(hole_rates, dtype=float)
    if not is_tcad:
        Conductive = np.array(conductive_values, dtype=float)

    # The regions are saved one after the other, and a device of several of
    # them would otherwise run along x back to its first region and draw a
    # line that returns: sort every profile by x before it is used or drawn.
    order = np.argsort(x, kind="stable")
    x = x[order]
    Potential = Potential[order]
    NetDoping = NetDoping[order]
    Electrons = Electrons[order]
    Holes = Holes[order]
    if save_trapping:
        TrappingRate_n = TrappingRate_n[order]
        TrappingRate_p = TrappingRate_p[order]
    if not is_tcad:
        Conductive = Conductive[order]

    if not is_tcad:
        # The undepleted bulk at this bias, per area: its resistance and its
        # capacitance, which a run takes with the area factor of the device.
        mu_n = np.asarray(mobility_n)[order]
        mu_p = np.asarray(mobility_p)[order]
        width, resistance = undepleted_bulk(x, Electrons, Holes, NetDoping, mu_n, mu_p)
        undepleted = [
            (_depth_um(start), _depth_um(end))
            for start, end in undepleted_intervals(x, Electrons, Holes, NetDoping, mu_n, mu_p)
        ]
        layer = {
            "voltage_V": float(v),
            "undepleted_width_um": width * 1e4,
            "specific_resistance_ohm_cm2": resistance,
            "specific_capacitance_pF": 1e12 * permittivity / width if width else None,
            "per": "cm^2",
        }
        with written_whole(os.path.join(path, bias_file_name(v, ".undepleted.json"))) as file:
            json.dump(layer, file, indent=2, allow_nan=False)
        save_solved(path, "undepleted", float(v))

    boundaries = devsim_draw.doping_boundaries(_depth_um(x), NetDoping)
    devsim_draw.draw_profile(
        _depth_um(x), [(Potential, figures.TOTAL, None)],
        figures.label("Potential", "V"), path, "potential", (v, "V"), boundaries=boundaries)
    if save_trapping and (TrappingRate_n.any() or TrappingRate_p.any()):
        devsim_draw.draw_profile(
            _depth_um(x),
            [(TrappingRate_n / figures.UNIT["s-1"], figures.ELECTRON, "electrons"),
             (TrappingRate_p / figures.UNIT["s-1"], figures.HOLE, "holes")],
            figures.label("Trapping rate", "s-1"), path, "trapping_rate", (v, "V"), log=True,
            boundaries=boundaries)

    field_values: list[float] = []
    if is_tcad:
        for region in regions:
            node_models = devsim.get_node_model_list(device=device, region=region)
            if E in node_models:
                field_values.extend(devsim.get_node_model_values(device=device, region=region, name=E))
            elif "ElectricField" in node_models:
                field_values.extend(devsim.get_node_model_values(device=device, region=region, name="ElectricField"))
            else:
                raise ValueError(
                    f"the region {region} of the TCAD file holds no {E} or ElectricField"
                )
        ElectricField = np.array(field_values)[order]
        devsim_draw.draw_profile(
            _depth_um(x), [(_electric_field_kv_per_cm(ElectricField), figures.TOTAL, None)],
            figures.label("Electric field", "kV/cm"), path, "electric_field", (v, "V"),
            boundaries=boundaries)
    else:
        edge_midpoints: list[float] = []
        for region in regions:
            devsim.edge_average_model(device=device, region=region, node_model="x", edge_model="xmid")
            edge_midpoints.extend(devsim.get_edge_model_values(device=device, region=region, name="xmid"))
            field_values.extend(devsim.get_edge_model_values(device=device, region=region, name=E))
        x_mid = np.array(edge_midpoints)  # get x-node values
        ElectricField = np.array(field_values)  # get y-node values
        mid_order = np.argsort(x_mid, kind="stable")
        x_mid = x_mid[mid_order]
        ElectricField = ElectricField[mid_order]
        devsim_draw.draw_profile(
            _depth_um(x_mid), [(_electric_field_kv_per_cm(ElectricField), figures.TOTAL, None)],
            figures.label("Electric field", "kV/cm"), path, "electric_field", (v, "V"),
            boundaries=boundaries, undepleted=undepleted)

    metadata = {}
    metadata['voltage'] = v
    metadata['dimension'] = 1

    fields = {
        "Potential": Potential,
        "Electrons": Electrons,
        "Holes": Holes,
    }
    if save_trapping:
        fields["TrappingRate_p"] = TrappingRate_p
        fields["TrappingRate_n"] = TrappingRate_n
    if not is_tcad:
        fields["Conductive"] = Conductive
    if v == 0 or is_tcad:
        fields["NetDoping"] = NetDoping

    for name, values in fields.items():  # scalar field on mesh point (instead of on edge)
        with open(field_pickle_path(path, name, v), 'wb') as file:
            data: dict[str, object] = {}
            data['values'] = values
            data['points'] = x
            data['metadata'] = metadata
            pickle.dump(data, file)

def milestone_save_wf_1D(device, v, path, contact_name, is_tcad):
    save_wf_path = os.path.join(path, contact_name)
    create_path(save_wf_path)

    x_nodes: list[float] = []
    potential_values: list[float] = []
    field_values: list[float] = []
    edge_midpoints: list[float] = []

    regions = _semiconductor_regions(device, _SKIP_MATERIALS)
    _require_regions(regions, 1, weighting=True)
    for region in regions:
        x_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="x"))
        potential_values.extend(devsim.get_node_model_values(device=device, region=region, name="Potential")) # get the potential data
        devsim.edge_average_model(device=device, region=region, node_model="x", edge_model="xmid")
        field_values.extend(devsim.get_edge_model_values(device=device, region=region, name="ElectricField"))
        edge_midpoints.extend(devsim.get_edge_model_values(device=device, region=region, name="xmid"))
    
    x = np.array(x_nodes) # get x-node values
    Potential = np.array(potential_values) # get the potential data
    x_mid = np.array(edge_midpoints) # get x-node values
    ElectricField = np.array(field_values) # get y-node values

    # `path` is the weightingfield folder of the field folder, which holds the plots
    field_path = os.path.dirname(os.path.normpath(path))
    electrode = re.sub(r"[^a-z0-9_]", "_", contact_name.lower())
    # the weighting field is solved with a constant doping: the boundaries
    # come from the doping of the field, which the field folder holds
    with open(field_pickle_path(field_path, "NetDoping", 0), "rb") as file:
        doping = pickle.load(file)
    boundaries = devsim_draw.doping_boundaries(_depth_um(np.asarray(doping["points"])), doping["values"])
    devsim_draw.draw_profile(
        _depth_um(x), [(Potential, figures.TOTAL, None)],
        "Weighting potential", field_path, "weighting_potential", electrode, (v, "V"),
        boundaries=boundaries)
    devsim_draw.draw_profile(
        _depth_um(x_mid), [(ElectricField * 1e2 / figures.UNIT["cm-1"], figures.TOTAL, None)],
        figures.label("Weighting field", "cm-1"), field_path, "weighting_field", electrode, (v, "V"),
        boundaries=boundaries)

    metadata = {}
    metadata['voltage'] = v
    metadata['dimension'] = 1
    
    for name in ['Potential']: # scalar field on mesh point (instead of on edge)
        with open(field_pickle_path(save_wf_path, name, v),'wb') as file:
            data: dict[str, object] = {}
            data['values'] = eval(name) # refer to the object with given name
            data['points'] = x
            data['metadata'] = metadata
            pickle.dump(data, file)

def milestone_save_2D(device, v, path, is_tcad, is_flip=False, axes=None, trapping_rates=None, shared_section=False):
    if is_tcad:
        U = "ElectrostaticPotential"
        Doping = "DopingConcentration"
        e = "eDensity"
        h = "hDensity"
        geometry_scale = 1e-4  # TCAD uses um
        regions = tcad_semiconductor_regions(device)
    else:
        U = "Potential"
        Doping = "NetDoping"
        e = "Electrons"
        h = "Holes"
        trap_n = "TrappingRate_n"
        trap_p = "TrappingRate_p"
        geometry_scale = 1  # Devsim uses cm
        regions = [
            region
            for region in devsim.get_region_list(device=device)
            if not _is_skipped_material(
                devsim.get_material(device=device, region=region), _SKIP_MATERIALS
            )
        ]

    _axes_required(axes)
    _require_regions(regions, 2)
    save_trapping = (not is_tcad) or (trapping_rates is not None)
    x_nodes: list[float] = []
    y_nodes: list[float] = []
    elements = []
    potential_values: list[float] = []
    doping_values: list[float] = []
    electron_values: list[float] = []
    hole_values: list[float] = []
    electron_rates: list[float] = []
    hole_rates: list[float] = []
    Conductive: list[float] = []
    mobility_n: list[float] = []
    mobility_p: list[float] = []
    volumes = []

    for region in regions:
        elements.append(_region_elements(device, region, len(x_nodes), 2))
        region_x = devsim.get_node_model_values(device=device, region=region, name="x")
        x_nodes.extend(region_x)
        y_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="y"))
        potential_values.extend(devsim.get_node_model_values(device=device, region=region, name=U))
        doping_values.extend(devsim.get_node_model_values(device=device, region=region, name=Doping))
        electron_values.extend(devsim.get_node_model_values(device=device, region=region, name=e))
        hole_values.extend(devsim.get_node_model_values(device=device, region=region, name=h))
        if is_tcad:
            if trapping_rates is not None:
                rate_n, rate_p = _region_trapping_rates(region, len(region_x), trapping_rates)
                electron_rates.extend(rate_n)
                hole_rates.extend(rate_p)
        else:
            electron_rates.extend(devsim.get_node_model_values(device=device, region=region, name=trap_n))
            hole_rates.extend(devsim.get_node_model_values(device=device, region=region, name=trap_p))
            Conductive.extend(conductive_of_region(device, region))
            volumes.extend(devsim.get_node_model_values(device=device, region=region, name="NodeVolume"))
            mobility_n.extend(devsim.get_node_model_values(device=device, region=region, name="ElectronLowFieldMobility"))
            mobility_p.extend(devsim.get_node_model_values(device=device, region=region, name="HoleLowFieldMobility"))
            permittivity = float(devsim.get_parameter(device=device, region=region, name="Permittivity"))

    if not is_tcad and axes is not None and "z" in axes:
        # The undepleted bulk at this bias, per area: its mean width over the
        # span of the mesh across the depth, and its resistance times its
        # area, which a run takes with the area of the device.
        coordinates = dict(zip(axes, (x_nodes, y_nodes)))
        span = 1.0
        for axis in axes:
            if axis != "z":
                span *= float(np.max(coordinates[axis]) - np.min(coordinates[axis]))
        width, resistance = undepleted_layer_of_mesh(volumes, span, electron_values, hole_values, doping_values, mobility_n, mobility_p)
        layer = {
            "voltage_V": float(v),
            "undepleted_width_um": width * 1e4,
            "specific_resistance_ohm_cm2": resistance,
            "specific_capacitance_pF": 1e12 * permittivity / width if width else None,
            "per": "cm^2",
        }
        with written_whole(os.path.join(path, bias_file_name(v, ".undepleted.json"))) as file:
            json.dump(layer, file, indent=2, allow_nan=False)
        save_solved(path, "undepleted", float(v))

    x = geometry_scale * np.array(x_nodes)  # get x-node values
    y = geometry_scale * np.array(y_nodes)  # get y-node values
    Potential = np.array(potential_values)  # get the potential data
    NetDoping = np.array(doping_values)
    Electrons = np.array(electron_values)
    Holes = np.array(hole_values)
    if save_trapping:
        TrappingRate_n = np.array(electron_rates, dtype=float)
        TrappingRate_p = np.array(hole_rates, dtype=float)

    if is_flip:
        x, y = y, x

    elements = np.concatenate(elements)
    points = np.column_stack([x, y])
    strength = devsim_draw.field_strength_at_nodes(points, elements, Potential)
    peak = devsim_draw.section_peak(points, strength) if shared_section else None
    boundaries = _depth_boundaries(axes, points, points, NetDoping, None if peak is None else peak[None, :])
    devsim_draw.draw_field_map(
        points, elements, Potential, axes, figures.label("Potential", "V"), path, "potential", (v, "V"),
        boundaries=boundaries, section_peak=peak)
    devsim_draw.draw_field_map(
        points, elements, _electric_field_kv_per_cm(strength), axes,
        figures.label("Electric field", "kV/cm"), path, "electric_field", (v, "V"), boundaries=boundaries, section_peak=peak)
    if save_trapping and (TrappingRate_n.any() or TrappingRate_p.any()):
        devsim_draw.draw_depth_profiles(
            points, elements,
            [(TrappingRate_n / figures.UNIT["s-1"], figures.ELECTRON, "electrons"),
             (TrappingRate_p / figures.UNIT["s-1"], figures.HOLE, "holes")],
            axes, figures.label("Trapping rate", "s-1"), path, "trapping_rate", (v, "V"), log=True,
            boundaries=boundaries if peak is None else _depth_boundaries(axes, points, points, NetDoping))

    metadata = {}
    metadata['voltage'] = v
    metadata['dimension'] = 2
    if not is_tcad and len(regions) == 1:
        metadata['triangles'] = elements

    fields: dict[str, np.ndarray | list[float]] = {
        "Potential": Potential,
        "Electrons": Electrons,
        "Holes": Holes,
    }
    if save_trapping:
        fields["TrappingRate_p"] = TrappingRate_p
        fields["TrappingRate_n"] = TrappingRate_n
    if not is_tcad:
        fields["Conductive"] = Conductive
    if v == 0 or is_tcad:
        fields["NetDoping"] = NetDoping

    transposed_list = list(map(list, zip(x, y)))
    for name, values in fields.items():  # scalar field on mesh point (instead of on edge)
        with open(field_pickle_path(path, name, v), 'wb') as file:
            data: dict[str, object] = {}
            data['values'] = values
            data['points'] = transposed_list
            data['metadata'] = metadata
            pickle.dump(data, file)


def milestone_save_wf_2D(device, v, path, contact_name, is_tcad, is_flip=False, cells_either_side=None, axes=None, shared_section=False):
    _axes_required(axes)
    save_wf_path = os.path.join(path,contact_name)
    create_path(save_wf_path)

    x_nodes: list[float] = []
    y_nodes: list[float] = []
    elements = []
    potential_values: list[float] = []

    regions = _semiconductor_regions(device, _SKIP_MATERIALS)
    _require_regions(regions, 2, weighting=True)
    for region in regions:
        print(devsim.get_material(device=device, region=region))
        elements.append(_region_elements(device, region, len(x_nodes), 2))
        x_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="x"))
        y_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="y"))
        potential_values.extend(devsim.get_node_model_values(device=device, region=region, name="Potential")) # get the potential data
    
    x = np.array(x_nodes) # get x-node values
    y = np.array(y_nodes) # get y-node values
    Potential = np.array(potential_values) # get the potential data

    if is_flip:
        x, y = y, x

    elements = np.concatenate(elements)
    points = np.column_stack([x, y])
    electrode_points = _electrode_points(device, contact_name, 2, is_flip)
    # `path` is the weightingfield folder of the field folder, which holds the plots
    field_path = os.path.dirname(os.path.normpath(path))
    electrode = re.sub(r"[^a-z0-9_]", "_", contact_name.lower())
    strength = devsim_draw.field_strength_at_nodes(points, elements, Potential)
    peak = devsim_draw.section_peak(points, strength) if shared_section else None
    boundaries = _stored_doping_boundaries(field_path, axes, points, electrode_points)
    devsim_draw.draw_field_map(
        points, elements, Potential, axes, "Weighting potential", field_path,
        "weighting_potential", electrode, (v, "V"), electrode=electrode_points, boundaries=boundaries, section_peak=peak)
    devsim_draw.draw_field_map(
        points, elements, strength * 1e2 / figures.UNIT["cm-1"], axes,
        figures.label("Weighting field", "cm-1"), field_path,
        "weighting_field", electrode, (v, "V"), electrode=electrode_points, boundaries=boundaries, section_peak=peak)

    metadata = {}
    metadata['voltage'] = v
    metadata['dimension'] = 2
    if not is_tcad and len(regions) == 1:
        metadata['triangles'] = elements
    if cells_either_side is not None:
        # the potential is on a row of cells, the electrode in the middle one
        metadata['cells_either_side'] = cells_either_side

    for name in ['Potential']: # scalar field on mesh point (instead of on edge)
        with open(field_pickle_path(save_wf_path, name, v),'wb') as file:
            data: dict[str, object] = {}
            data['values'] = eval(name) # refer to the object with given name
            merged_list = [x, y]
            transposed_list = list(map(list, zip(*merged_list)))
            data['points'] = transposed_list
            data['metadata'] = metadata
            pickle.dump(data, file)

def milestone_save_3D(device, v, path, is_tcad, is_flip=False, axes=None, trapping_rates=None):
    if is_tcad:
        U = "ElectrostaticPotential"
        Doping = "DopingConcentration"
        e = "eDensity"
        h = "hDensity"
        geometry_scale = 1e-4
        regions = tcad_semiconductor_regions(device)
    else:
        U = "Potential"
        Doping = "NetDoping"
        e = "Electrons"
        h = "Holes"
        trap_n = "TrappingRate_n"
        trap_p = "TrappingRate_p"
        geometry_scale = 1
        regions = [
            region
            for region in devsim.get_region_list(device=device)
            if not _is_skipped_material(
                devsim.get_material(device=device, region=region), _SKIP_MATERIALS
            )
        ]

    _axes_required(axes)
    _require_regions(regions, 3)
    save_trapping = (not is_tcad) or (trapping_rates is not None)
    x_nodes: list[float] = []
    y_nodes: list[float] = []
    z_nodes: list[float] = []
    elements = []
    potential_values: list[float] = []
    doping_values: list[float] = []
    electron_values: list[float] = []
    hole_values: list[float] = []
    electron_rates: list[float] = []
    hole_rates: list[float] = []
    Conductive: list[float] = []
    mobility_n: list[float] = []
    mobility_p: list[float] = []
    volumes = []
    materials: list[int] = []
    material_codes: dict[str, int] = {}

    for region in regions:
        elements.append(_region_elements(device, region, len(x_nodes), 3))
        region_x = devsim.get_node_model_values(device=device, region=region, name="x")
        material = devsim.get_material(device=device, region=region)
        materials.extend(
            [material_codes.setdefault(material, len(material_codes))] * len(region_x)
        )
        x_nodes.extend(region_x)
        y_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="y"))
        z_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="z"))
        potential_values.extend(devsim.get_node_model_values(device=device, region=region, name=U))
        doping_values.extend(devsim.get_node_model_values(device=device, region=region, name=Doping))
        electron_values.extend(devsim.get_node_model_values(device=device, region=region, name=e))
        hole_values.extend(devsim.get_node_model_values(device=device, region=region, name=h))
        if is_tcad:
            if trapping_rates is not None:
                rate_n, rate_p = _region_trapping_rates(region, len(region_x), trapping_rates)
                electron_rates.extend(rate_n)
                hole_rates.extend(rate_p)
        else:
            electron_rates.extend(devsim.get_node_model_values(device=device, region=region, name=trap_n))
            hole_rates.extend(devsim.get_node_model_values(device=device, region=region, name=trap_p))
            Conductive.extend(conductive_of_region(device, region))
            volumes.extend(devsim.get_node_model_values(device=device, region=region, name="NodeVolume"))
            mobility_n.extend(devsim.get_node_model_values(device=device, region=region, name="ElectronLowFieldMobility"))
            mobility_p.extend(devsim.get_node_model_values(device=device, region=region, name="HoleLowFieldMobility"))
            permittivity = float(devsim.get_parameter(device=device, region=region, name="Permittivity"))

    if not is_tcad and axes is not None and "z" in axes:
        # The undepleted bulk at this bias, per area: its mean width over the
        # span of the mesh across the depth, and its resistance times its
        # area, which a run takes with the area of the device.
        coordinates = dict(zip(axes, (x_nodes, y_nodes, z_nodes)))
        span = 1.0
        for axis in axes:
            if axis != "z":
                span *= float(np.max(coordinates[axis]) - np.min(coordinates[axis]))
        width, resistance = undepleted_layer_of_mesh(volumes, span, electron_values, hole_values, doping_values, mobility_n, mobility_p)
        layer = {
            "voltage_V": float(v),
            "undepleted_width_um": width * 1e4,
            "specific_resistance_ohm_cm2": resistance,
            "specific_capacitance_pF": 1e12 * permittivity / width if width else None,
            "per": "cm^2",
        }
        with written_whole(os.path.join(path, bias_file_name(v, ".undepleted.json"))) as file:
            json.dump(layer, file, indent=2, allow_nan=False)
        save_solved(path, "undepleted", float(v))

    x = geometry_scale * np.array(x_nodes)
    y = geometry_scale * np.array(y_nodes)
    z = geometry_scale * np.array(z_nodes)
    Potential = np.array(potential_values)
    NetDoping = np.array(doping_values)
    Electrons = np.array(electron_values)
    Holes = np.array(hole_values)
    if save_trapping:
        TrappingRate_n = np.array(electron_rates, dtype=float)
        TrappingRate_p = np.array(hole_rates, dtype=float)

    elements = np.concatenate(elements)
    points = np.column_stack([x, y, z])
    if is_flip:
        # the same reversal of the coordinates as the conductive part and the
        # weighting field of an imported field take
        points = points[:, ::-1]
    boundaries = _depth_boundaries(axes, points, points, NetDoping)
    devsim_draw.draw_field_map(
        points, elements, Potential, axes, figures.label("Potential", "V"), path, "potential", (v, "V"),
        boundaries=boundaries)
    # the same for the DEVSIM and the TCAD field: the modulus of the gradient of the potential
    strength = devsim_draw.field_strength_at_nodes(points, elements, Potential)
    devsim_draw.draw_field_map(
        points, elements, _electric_field_kv_per_cm(strength), axes,
        figures.label("Electric field", "kV/cm"), path, "electric_field", (v, "V"), boundaries=boundaries)
    if save_trapping and (TrappingRate_n.any() or TrappingRate_p.any()):
        devsim_draw.draw_depth_profiles(
            points, elements,
            [(TrappingRate_n / figures.UNIT["s-1"], figures.ELECTRON, "electrons"),
             (TrappingRate_p / figures.UNIT["s-1"], figures.HOLE, "holes")],
            axes, figures.label("Trapping rate", "s-1"), path, "trapping_rate", (v, "V"), log=True,
            boundaries=boundaries)

    metadata = {
        "voltage": v,
        "dimension": 3,
    }

    fields: dict[str, np.ndarray | list[float]] = {
        "Potential": Potential,
        "Electrons": Electrons,
        "Holes": Holes,
    }
    if save_trapping:
        fields["TrappingRate_p"] = TrappingRate_p
        fields["TrappingRate_n"] = TrappingRate_n
    if not is_tcad:
        fields["Conductive"] = Conductive
    if v == 0 or is_tcad:
        fields["NetDoping"] = NetDoping

    point_list = points.tolist()
    shared_points, shared_elements, fields["Potential"] = _shared_nodes(
        points, elements, materials, Potential
    )
    for name, values in fields.items():
        save_path = field_pickle_path(path, name, v)
        with open(save_path, "wb") as file:
            data = {
                "values": values,
                "points": shared_points.tolist() if name == "Potential" else point_list,
                "elements": shared_elements if name == "Potential" else elements,
                "metadata": metadata,
            }
            pickle.dump(data, file)

def milestone_save_wf_3D(device, v, path, contact_name, is_tcad, is_flip=False, axes=None):
    _axes_required(axes)
    save_wf_path = os.path.join(path, contact_name)
    create_path(save_wf_path)

    x_nodes: list[float] = []
    y_nodes: list[float] = []
    z_nodes: list[float] = []
    elements = []
    potential_values: list[float] = []

    regions = _semiconductor_regions(device, _SKIP_MATERIALS)
    _require_regions(regions, 3, weighting=True)
    for region in regions:
        elements.append(_region_elements(device, region, len(x_nodes), 3))
        x_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="x"))
        y_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="y"))
        z_nodes.extend(devsim.get_node_model_values(device=device, region=region, name="z"))
        potential_values.extend(devsim.get_node_model_values(device=device, region=region, name="Potential"))

    x = np.array(x_nodes)
    y = np.array(y_nodes)
    z = np.array(z_nodes)
    Potential = np.array(potential_values)

    elements = np.concatenate(elements)
    points = np.column_stack([x, y, z])
    if is_flip:
        points = points[:, ::-1]
    electrode_points = _electrode_points(device, contact_name, 3, is_flip)
    # `path` is the weightingfield folder of the field folder, which holds the plots
    field_path = os.path.dirname(os.path.normpath(path))
    electrode = re.sub(r"[^a-z0-9_]", "_", contact_name.lower())
    boundaries = _stored_doping_boundaries(field_path, axes, points, electrode_points)
    devsim_draw.draw_field_map(
        points, elements, Potential, axes, "Weighting potential", field_path,
        "weighting_potential", electrode, (v, "V"), electrode=electrode_points, boundaries=boundaries)
    strength = devsim_draw.field_strength_at_nodes(points, elements, Potential)
    devsim_draw.draw_field_map(
        points, elements, strength * 1e2 / figures.UNIT["cm-1"], axes,
        figures.label("Weighting field", "cm-1"), field_path,
        "weighting_field", electrode, (v, "V"), electrode=electrode_points, boundaries=boundaries)

    metadata = {}
    metadata['voltage'] = v
    metadata['dimension'] = 3
    metadata['contact_name'] = contact_name

    with open(field_pickle_path(save_wf_path, "Potential", v), 'wb') as file:
        data: dict[str, object] = {}
        data['values'] = Potential
        data['points'] = points.tolist()
        data["elements"] = elements
        data['metadata'] = metadata
        pickle.dump(data, file)

def save_record(path, **entries):
    """Write what a solve records about its field, the keys axes, read and
    solved, into node.json of the field node, beside what is recorded there
    already: the lifecycle writes its own keys into the same file. The file
    is written beside node.json and put in its place whole."""
    record = record_of(path)
    record.update(entries)
    target = os.path.join(path, NODE_RECORD)
    with open(target + ".part", "w") as file:
        json.dump(record, file, indent=2)
    os.replace(target + ".part", target)


def save_solved(path, asset, at):
    """Add to the "solved" entry of node.json that the folder now holds `asset`
    at `at`: {"potential": [0, 100.0, 200.0], "weighting": [200.0], ...}."""
    record = record_of(path)
    solved = record.get("solved", {})
    if at not in solved.setdefault(asset, []):
        solved[asset].append(at)
    save_record(path, solved=solved)


def save_milestone(
    device,
    v,
    path,
    dimension,
    contact_name,
    is_wf,
    is_tcad=False,
    is_flip=False,
    cells_either_side=None,
    axes=None,
    trapping_rates=None,
    shared_section=False,
):
    if dimension not in (1, 2, 3):
        return
    if is_wf not in (True, False):
        print("==========RASER info ==========\nis_wf only has 2 values, True or False\n==========Error=========")
        return
    if dimension == 1:
        if is_wf:
            milestone_save_wf_1D(device, v, path, contact_name, is_tcad)
        else:
            milestone_save_1D(device, v, path, is_tcad, trapping_rates=trapping_rates)
    if dimension == 2:
        if is_wf:
            milestone_save_wf_2D(device, v, path, contact_name, is_tcad, is_flip, cells_either_side, axes=axes,
                                 shared_section=shared_section)
        else:
            milestone_save_2D(device, v, path, is_tcad, is_flip, axes=axes, trapping_rates=trapping_rates,
                              shared_section=shared_section)
    if dimension == 3:
        if is_wf:
            milestone_save_wf_3D(device, v, path, contact_name, is_tcad, is_flip=is_flip, axes=axes)
        else:
            milestone_save_3D(
                device, v, path, is_tcad, is_flip=is_flip, axes=axes, trapping_rates=trapping_rates
            )
